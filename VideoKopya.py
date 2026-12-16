# -*- coding: utf-8 -*-
"""Video-only exact duplicate detection, quarantine, restore and verified purge."""
import csv
import datetime as dt
import hashlib
import json
import os
import queue
import re
import stat
import threading
import time
import uuid
from collections import defaultdict
from pathlib import Path

from SmartMediaOrganizer import media_kind, is_link_or_junction, human, open_file, QUARANTINE_DIR, VIDEO_QUARANTINE_DIR, PHOTO_QUARANTINE_DIR, FACE_OUTPUT_DIR, clean_csv
from Duzlestir import absolute, within, move_no_overwrite, safe_regular

QDIR=VIDEO_QUARANTINE_DIR
FORMAT='SMO_VIDEO_DUP_1'
BLOCK=256*1024
CHUNK=4*1024*1024

def signature(st):
    return [st.st_size,st.st_mtime_ns,st.st_ctime_ns,st.st_dev,st.st_ino]

def check_cancel(cancel):
    if cancel.is_set(): raise InterruptedError('İşlem durduruldu.')

def valid_file(path, expected=None):
    st=os.stat(path,follow_symlinks=False)
    if not safe_regular(path,st): raise OSError('Normal video dosyası değil.')
    if expected is not None and signature(st)!=expected: raise OSError('Dosya tarama sonrasında değişmiş.')
    return st

def sample_digest(row,cancel):
    path=row['path']; expected=row['sig']
    valid_file(path,expected)
    size=expected[0]
    h=hashlib.sha256()
    with open(path,'rb') as f:
        for offset in sorted({0,max(0,size//2-BLOCK//2),max(0,size-BLOCK)}):
            check_cancel(cancel)
            f.seek(offset)
            h.update(f.read(BLOCK))
    valid_file(path,expected)
    return h.hexdigest()

def full_digest(path,cancel,expected=None,on_bytes=lambda n:None):
    before=valid_file(path,expected)
    h=hashlib.sha256()
    with open(path,'rb') as f:
        while True:
            check_cancel(cancel)
            buf=f.read(CHUNK)
            if not buf: break
            h.update(buf); on_bytes(len(buf))
    valid_file(path,signature(before))
    return h.hexdigest()

def keeper_order(row):
    p=Path(row['path'])
    # Prefer names without numeric copy suffix, then short names, then lexical.
    return (bool(re.search(r'[_-][0-9]{3,}$',p.stem)),len(p.name),p.name.casefold(),str(p).casefold())

def scan_videos(root,cancel=None,progress=lambda e:None):
    cancel=cancel or threading.Event()
    root=absolute(root)
    if not root.is_dir() or is_link_or_junction(root) or QDIR in root.parts:
        raise ValueError('Geçerli bir video klasörü seçin.')
    sizes=defaultdict(list); errors=[]; count=0; total_bytes=0; empty=0
    last=0.0
    def emit(stage,**kw):
        nonlocal last
        now=time.monotonic()
        if now-last>.15 or kw.pop('force',False):
            progress({'stage':stage,**kw}); last=now
    def onerror(e): errors.append({'path':str(getattr(e,'filename',root)),'error':str(e)})
    for folder,dirs,names in os.walk(root,topdown=True,followlinks=False,onerror=onerror):
        check_cancel(cancel)
        dirs[:]=[d for d in dirs if d not in (QDIR,QUARANTINE_DIR,PHOTO_QUARANTINE_DIR,FACE_OUTPUT_DIR) and not is_link_or_junction(Path(folder)/d)]
        for name in names:
            check_cancel(cancel)
            path=absolute(Path(folder)/name)
            if media_kind(path)!='Video': continue
            try:
                st=valid_file(path)
                count+=1; total_bytes+=st.st_size
                if st.st_size==0: empty+=1; continue
                sizes[st.st_size].append({'path':str(path),'sig':signature(st)})
            except OSError as e: errors.append({'path':str(path),'error':str(e)})
            emit('Envanter',count=count)
    candidate_groups=[group for group in sizes.values() if len(group)>1]
    candidates=sum(len(group) for group in candidate_groups)
    samples=[]
    n=0
    for group in candidate_groups:
        split=defaultdict(list)
        for row in group:
            check_cancel(cancel)
            try: split[sample_digest(row,cancel)].append(row)
            except OSError as e: errors.append({'path':row['path'],'error':str(e)})
            n+=1
            emit('Örnek karşılaştırma',done=n,total=candidates)
        samples.extend(g for g in split.values() if len(g)>1)
    hash_bytes=sum(row['sig'][0] for group in samples for row in group)
    bytes_done=0; duplicate_groups=[]
    for group in samples:
        split=defaultdict(list)
        for row in group:
            check_cancel(cancel)
            file_read=0
            def on_bytes(n):
                nonlocal file_read
                file_read+=n
                emit('SHA-256 doğrulama',done=bytes_done+file_read,total=hash_bytes)
            try:
                digest=full_digest(row['path'],cancel,row['sig'],on_bytes)
                split[digest].append(row)
            except OSError as e: errors.append({'path':row['path'],'error':str(e)})
            bytes_done+=row['sig'][0]
            emit('SHA-256 doğrulama',done=bytes_done,total=hash_bytes)
        for digest,rows in split.items():
            if len(rows)>1:
                ordered=sorted(rows,key=keeper_order)
                duplicate_groups.append({'sha256':digest,'size':ordered[0]['sig'][0],
                                         'keep':ordered[0],'copies':ordered[1:]})
    duplicate_groups.sort(key=lambda g:(-g['size'],g['keep']['path'].casefold()))
    emit('Tamamlandı',force=True,count=count)
    return {'format':FORMAT,'root':str(root),'videos':count,'bytes':total_bytes,'same_size_candidates':candidates,
            'hash_bytes':hash_bytes,'empty':empty,'groups':duplicate_groups,'errors':errors,
            'extras':sum(len(g['copies']) for g in duplicate_groups),
            'potential':sum(g['size']*len(g['copies']) for g in duplicate_groups)}

def path_allowed(p,root):
    return within(p,root) and p!=root and not within(p,root/QDIR) and media_kind(p)=='Video'

def create_manifest(plan,cancel,progress):
    root=absolute(plan['root'])
    if not root.is_dir() or is_link_or_junction(root): raise ValueError('Kaynak klasör artık geçerli değil.')
    qroot=root/QDIR
    if os.path.lexists(qroot) and (not qroot.is_dir() or is_link_or_junction(qroot)):
        raise ValueError('Karantina hedefi normal bir klasör değil.')
    qroot.mkdir(exist_ok=True)
    batch=qroot/(dt.datetime.now().strftime('%Y%m%d_%H%M%S')+'_'+uuid.uuid4().hex[:8])
    batch.mkdir()
    entries=[]
    for group in plan['groups']:
        for copy in group['copies']:
            entries.append({'original':copy['path'],'original_sig':copy['sig'],
                            'keeper':group['keep']['path'],'keeper_sig':group['keep']['sig'],
                            'sha256':group['sha256'],'stored':f'{len(entries):08d}'+Path(copy['path']).suffix})
    manifest=batch/'geri_yukleme.json'
    with manifest.open('x',encoding='utf-8') as f:
        json.dump({'format':FORMAT,'root':str(root),'entries':entries},f,ensure_ascii=False,indent=2)
        f.flush(); os.fsync(f.fileno())
    moved=0; failed=[]
    journal=batch/'durum.jsonl'
    with journal.open('x',encoding='utf-8') as f:
        for i,item in enumerate(entries):
            if cancel.is_set(): break
            try:
                src,keep=absolute(item['original']),absolute(item['keeper'])
                if not path_allowed(src,root) or not path_allowed(keep,root) or src==keep:
                    raise ValueError('Geçersiz kaynak veya korunacak dosya.')
                st=valid_file(src,item['original_sig']); valid_file(keep,item['keeper_sig'])
                if st.st_dev!=batch.stat().st_dev: raise OSError('Farklı disk; taşınmadı.')
                stored=batch/item['stored']
                f.write(json.dumps({'i':i,'status':'started'})+'\n'); f.flush()
                move_no_overwrite(src,stored)
                f.write(json.dumps({'i':i,'status':'moved'})+'\n'); moved+=1
            except (OSError,ValueError,KeyError,TypeError) as e:
                failed.append({'path':item['original'],'error':str(e)})
                f.write(json.dumps({'i':i,'status':'failed','error':str(e)},ensure_ascii=False)+'\n')
            f.flush(); progress(i+1,len(entries))
    return {'manifest':str(manifest),'moved':moved,'failed':failed,'remaining':len(entries)-moved-len(failed)}

def load_manifest(path):
    manifest=absolute(path)
    if manifest.name!='geri_yukleme.json' or manifest.parent.parent.name!=QDIR:
        raise ValueError('Video karantinasındaki geri_yukleme.json dosyasını seçin.')
    if is_link_or_junction(manifest.parent) or is_link_or_junction(manifest.parent.parent):
        raise ValueError('Karantina bağlantı olamaz.')
    data=json.loads(manifest.read_text(encoding='utf-8'))
    root=absolute(data['root']); batch=manifest.parent
    if data.get('format')!=FORMAT or batch.parent!=root/QDIR:
        raise ValueError('Geçersiz video karantina kaydı.')
    status={}
    with (batch/'durum.jsonl').open(encoding='utf-8') as f:
        for line in f:
            try:
                rec=json.loads(line); status[rec['i']]=rec['status']
            except (ValueError,KeyError,TypeError): pass
    return root,batch,data['entries'],status

def entry_paths(item,root,batch):
    src=absolute(item['original']); keeper=absolute(item['keeper'])
    name=item['stored']
    if not path_allowed(src,root) or not path_allowed(keeper,root) or src==keeper:
        raise ValueError('Geçersiz kayıt.')
    if not isinstance(name,str) or not re.fullmatch(r'[0-9]{8}\.[a-zA-Z0-9]+',name) or media_kind(name)!='Video':
        raise ValueError('Geçersiz karantina dosya adı.')
    return src,keeper,batch/name

def restore_manifest(path,cancel,progress):
    root,batch,entries,status=load_manifest(path)
    restored=0; failures=[]
    for i,item in enumerate(entries):
        if cancel.is_set(): break
        try:
            if status.get(i) not in ('started','moved'): continue
            src,keeper,stored=entry_paths(item,root,batch)
            if not stored.exists(): continue
            st=valid_file(stored)
            if (st.st_size,st.st_mtime_ns)!=tuple(item['original_sig'][:2]):
                raise OSError('Karantina dosyası değişmiş.')
            if os.path.lexists(src): raise OSError('Orijinal yol dolu; üzerine yazılmadı.')
            if not src.parent.is_dir() or is_link_or_junction(src.parent):
                raise OSError('Orijinal klasör mevcut değil veya bağlantı.')
            if src.parent.stat().st_dev!=st.st_dev: raise OSError('Farklı disk.')
            move_no_overwrite(stored,src); restored+=1
        except (OSError,ValueError,TypeError,KeyError) as e:
            failures.append({'path':item.get('original','?'),'error':str(e)})
        finally: progress(i+1,len(entries))
    return {'restored':restored,'failed':failures}

def purge_manifest(path,cancel,progress):
    """Irreversible unlink of verified extra copies *inside this quarantine only*."""
    root,batch,entries,status=load_manifest(path)
    removed=0; freed=0; failures=[]
    verified={}
    for i,item in enumerate(entries):
        if cancel.is_set(): break
        try:
            if status.get(i) not in ('started','moved'): continue
            src,keeper,stored=entry_paths(item,root,batch)
            if not stored.exists(): continue
            # If a move failed halfway or the original was restored, be conservative.
            if os.path.lexists(src): raise OSError('Orijinal yol dolu; elle kontrol edin.')
            keeper_st=valid_file(keeper,item['keeper_sig'])
            sha=item['sha256']
            lookup=(str(keeper),tuple(signature(keeper_st)),sha)
            if lookup not in verified:
                verified[lookup]=(full_digest(keeper,cancel,signature(keeper_st))==sha)
            if not verified[lookup]: raise OSError('Arşivde saklanan video içerik olarak doğrulanamadı.')
            st=valid_file(stored)
            if (st.st_size,st.st_mtime_ns)!=tuple(item['original_sig'][:2]):
                raise OSError('Karantina dosyası değişmiş.')
            if full_digest(stored,cancel,signature(st))!=sha:
                raise OSError('Karantina video içeriği eşleşmedi.')
            valid_file(keeper,item['keeper_sig'])
            valid_file(stored,signature(st))
            check_cancel(cancel)
            os.unlink(stored) # Only the verified quarantine entry, never a source file.
            removed+=1; freed+=st.st_size
        except InterruptedError:
            if cancel.is_set(): break
            failures.append({'path':item.get('original','?'),'error':'İşlem kesildi.'})
        except (OSError,ValueError,TypeError,KeyError) as e:
            failures.append({'path':item.get('original','?'),'error':str(e)})
        finally: progress(i+1,len(entries))
    return {'removed':removed,'logical_bytes':freed,'failed':failures}

def export_plan(plan,path):
    if Path(path).suffix.lower()!='.csv': raise ValueError('CSV uzantısı gerekli.')
    with open(path,'w',encoding='utf-8-sig',newline='') as f:
        w=csv.writer(f,delimiter=';'); w.writerow(['Grup','İşlem','Boyut (bayt)','Dosya','SHA-256'])
        for i,g in enumerate(plan['groups'],1):
            for action,row in [('KORU',g['keep'])]+[('KOPYA',p) for p in g['copies']]:
                w.writerow([i,action,g['size'],clean_csv(row['path']),g['sha256']])

def launch():
    import tkinter as tk
    from tkinter import ttk,filedialog,messagebox,simpledialog
    app=tk.Tk(); app.title('Smart Media Organizer | Video kopya temizliği • v0.9')
    app.geometry('1100x680'); app.minsize(780,520); app.configure(bg='#f2f5f8')
    style=ttk.Style(app); style.theme_use('clam')
    style.configure('TFrame',background='#f2f5f8')
    style.configure('TLabel',background='#f2f5f8',foreground='#26394b',font=('Segoe UI',10))
    style.configure('TButton',font=('Segoe UI',10),padding=7)
    style.configure('Accent.TButton',background='#187d85',foreground='white',font=('Segoe UI',10,'bold'))
    style.configure('Treeview',rowheight=29,font=('Segoe UI',9),background='white',fieldbackground='white')
    style.configure('Treeview.Heading',font=('Segoe UI',9,'bold'),background='#dde5ec')
    top=tk.Frame(app,bg='#142a40',padx=20,pady=16); top.pack(fill='x')
    tk.Label(top,text='VİDEO KOPYA TEMİZLİĞİ',bg='#142a40',fg='white',font=('Segoe UI',18,'bold')).pack(anchor='w')
    tk.Label(top,text='Aynı boyut → örnek karşılaştırma → tam SHA-256 • Her birebir kopya grubundan bir video korunur',bg='#142a40',fg='#bfd3e1',font=('Segoe UI',10)).pack(anchor='w',pady=(4,0))
    body=ttk.Frame(app,padding=(18,12)); body.pack(fill='both',expand=True)
    controls=ttk.Frame(body); controls.pack(fill='x')
    root_var=tk.StringVar(); state={'busy':False,'plan':None,'manifest':None,'cancel':None}
    out=queue.Queue()
    entry=ttk.Entry(controls,textvariable=root_var); entry.pack(side='left',fill='x',expand=True)
    def choose():
        path=filedialog.askdirectory(title='VIDEOLAR klasörünü seçin')
        if path: root_var.set(path)
    choose_btn=ttk.Button(controls,text='Video klasörü seç',command=choose); choose_btn.pack(side='left',padx=6)
    def run_task(kind,work):
        state['cancel']=threading.Event(); state['busy']=True; set_busy()
        bar.stop(); bar.configure(mode='determinate',maximum=100,value=0)
        def worker():
            try: out.put((kind,work(state['cancel'])))
            except InterruptedError: out.put(('cancel',None))
            except Exception as e: out.put(('error',str(e)))
        threading.Thread(target=worker,daemon=True).start()
    def scan():
        path=root_var.get().strip()
        if not path: messagebox.showinfo('Video kopya temizliği','Önce video klasörünü seçin.'); return
        state['plan']=None; tree.delete(*tree.get_children())
        status.set('Video envanteri hazırlanıyor…')
        run_task('scan',lambda cancel:scan_videos(path,cancel,lambda event:out.put(('progress',event))))
    scan_btn=ttk.Button(controls,text='Kopyaları bul',style='Accent.TButton',command=scan); scan_btn.pack(side='right')
    row=ttk.Frame(body); row.pack(fill='x',pady=8)
    status=tk.StringVar(value='Video klasörünü seçin ve kopyaları bulun.')
    summary=tk.StringVar(value='Henüz tarama yapılmadı.')
    def action_progress(n,total): out.put(('action_progress',(n,total))) if n%10==0 or n==total else None
    def quarantine():
        plan=state['plan']
        if not plan or not plan['extras']: return
        if absolute(root_var.get())!=absolute(plan['root']):
            messagebox.showerror('Video kopya temizliği','Klasör değişti; tekrar tarayın.'); return
        if not messagebox.askyesno('Kopyaları kaldır',f'{plan["extras"]} birebir video kopyası ({human(plan["potential"])}) arşivden karantinaya taşınacak. Her grubun KORU satırındaki dosya kalacak. Devam edilsin mi?'): return
        run_task('quarantine',lambda cancel:create_manifest(plan,cancel,action_progress))
    q_btn=ttk.Button(row,text='Kopyaları karantinaya al',command=quarantine); q_btn.pack(side='left')
    def report():
        if not state['plan']: return
        path=filedialog.asksaveasfilename(defaultextension='.csv',filetypes=[('CSV','*.csv')],initialfile='video_kopyalari.csv')
        if path:
            try: export_plan(state['plan'],path)
            except Exception as e: messagebox.showerror('CSV',str(e))
    csv_btn=ttk.Button(row,text='CSV raporu',command=report); csv_btn.pack(side='left',padx=5)
    def select_manifest():
        initial=str(Path(state['manifest']).parent) if state['manifest'] else root_var.get()
        return filedialog.askopenfilename(title='Video karantina geri_yukleme.json kaydını seçin',initialdir=initial or None,initialfile='geri_yukleme.json',filetypes=[('Manifest','*.json')])
    def restore():
        path=select_manifest()
        if path and messagebox.askyesno('Geri yükleme','Bu karantinadaki video kopyaları eski yerlerine geri taşınsın mı?'):
            run_task('restore',lambda cancel:restore_manifest(path,cancel,action_progress))
    restore_btn=ttk.Button(row,text='Geri yükle',command=restore); restore_btn.pack(side='left',padx=4)
    def purge():
        path=select_manifest()
        if not path: return
        try: _,batch,entries,_=load_manifest(path)
        except Exception as e: messagebox.showerror('Kalıcı silme',str(e)); return
        word=simpledialog.askstring('Kalıcı silme',f'Yalnızca şu karantinadaki birebir kopyalar, arşivdeki korunacak dosyalar yeniden doğrulandıktan sonra KALICI olarak silinecek:\n\n{batch}\n\nİşlem geri alınamaz. Silmeyi onaylamak için SIL yazın.')
        if word!='SIL': return
        run_task('purge',lambda cancel:purge_manifest(path,cancel,action_progress))
    purge_btn=ttk.Button(row,text='Karantinadakileri kalıcı sil',command=purge); purge_btn.pack(side='left',padx=4)
    def open_q():
        if state['manifest']:
            try: open_file(str(Path(state['manifest']).parent))
            except Exception as e: messagebox.showerror('Karantina',str(e))
    open_btn=ttk.Button(row,text='Karantinayı aç',command=open_q); open_btn.pack(side='left',padx=4)
    stop_btn=ttk.Button(row,text='Durdur',command=lambda:state['cancel'].set() if state['cancel'] else None); stop_btn.pack(side='right')
    bar=ttk.Progressbar(body,mode='determinate'); bar.pack(fill='x')
    ttk.Label(body,textvariable=status,wraplength=1000).pack(anchor='w',pady=(4,8))
    ttk.Label(body,textvariable=summary,font=('Segoe UI',11,'bold'),wraplength=1000).pack(anchor='w',pady=(0,8))
    pane=ttk.Frame(body); pane.pack(fill='both',expand=True)
    tree=ttk.Treeview(pane,columns=('group','action','size','path'),show='headings')
    for col,label,width in [('group','Grup',65),('action','İşlem',110),('size','Boyut',90),('path','Dosya yolu',760)]:
        tree.heading(col,text=label); tree.column(col,width=width,stretch=col=='path')
    tree.tag_configure('keep',background='#def2e8'); tree.tag_configure('copy',background='#fff1d5')
    y=ttk.Scrollbar(pane,orient='vertical',command=tree.yview); x=ttk.Scrollbar(pane,orient='horizontal',command=tree.xview)
    tree.configure(yscrollcommand=y.set,xscrollcommand=x.set)
    y.pack(side='right',fill='y'); x.pack(side='bottom',fill='x'); tree.pack(fill='both',expand=True)
    ttk.Label(body,text='Aynı boyutlu ama farklı içerikli dosyalar korunur. Önce karantina, sonra isteğe bağlı kalıcı silme.',wraplength=1000).pack(anchor='w',pady=8)
    def set_busy():
        busy=state['busy']
        for w in (entry,choose_btn,scan_btn,restore_btn,purge_btn): w.configure(state='disabled' if busy else 'normal')
        q_btn.configure(state='normal' if not busy and state['plan'] and state['plan']['extras'] else 'disabled')
        csv_btn.configure(state='normal' if not busy and state['plan'] else 'disabled')
        open_btn.configure(state='normal' if not busy and state['manifest'] else 'disabled')
        stop_btn.configure(state='normal' if busy else 'disabled')
    def poll():
        while True:
            try: kind,data=out.get_nowait()
            except queue.Empty: break
            if kind=='progress':
                stage=data['stage']
                if stage=='Envanter': status.set(f'{data["count"]} video bulundu.')
                elif stage=='Örnek karşılaştırma':
                    bar.configure(maximum=max(1,data['total']),value=data['done'])
                    status.set(f'Örnek karşılaştırma: {data["done"]}/{data["total"]}')
                elif stage=='SHA-256 doğrulama':
                    bar.configure(maximum=max(1,data['total']),value=data['done'])
                    status.set(f'SHA-256 doğrulama: {human(data["done"])} / {human(data["total"])}')
            elif kind=='action_progress':
                n,total=data; bar.configure(maximum=max(1,total),value=n); status.set(f'İşlem: {n}/{total}')
            else:
                state['busy']=False; state['cancel']=None
                bar.configure(maximum=100,value=100 if kind not in ('error','cancel') else 0)
                if kind=='scan':
                    state['plan']=data; tree.delete(*tree.get_children()); displayed=0
                    for i,g in enumerate(data['groups'],1):
                        for action,r in [('KORU',g['keep'])]+[('KOPYA',p) for p in g['copies']]:
                            if displayed>=2000: break
                            tree.insert('','end',values=(i,action,human(g['size']),r['path']),tags=('keep' if action=='KORU' else 'copy',)); displayed+=1
                        if displayed>=2000: break
                    summary.set(f'{data["videos"]:,} video • {data["same_size_candidates"]:,} aynı boyut adayı • {len(data["groups"]):,} birebir grup • {data["extras"]:,} fazla kopya • {human(data["potential"])} teorik alan • {len(data["errors"])} hata')
                    status.set('Tarama tamamlandı. '+('İlk 2.000 kayıt gösteriliyor; CSV tüm listeyi içerir.' if displayed==2000 else 'KORU satırı kalır, KOPYA satırları kaldırılabilir.'))
                elif kind=='quarantine':
                    state['manifest']=data['manifest']; state['plan']=None; tree.delete(*tree.get_children())
                    summary.set(f'{data["moved"]} kopya karantinaya taşındı • {len(data["failed"])} hata • {data["remaining"]} bekleyen')
                    status.set('Karantina hazır. Kalıcı silme isteğe bağlıdır.')
                    messagebox.showinfo('Karantina',summary.get()+'\n\n'+data['manifest']+'\n'+'\n'.join(f'{x["path"]}: {x["error"]}' for x in data['failed'][:4]))
                elif kind=='restore':
                    state['plan']=None; summary.set(f'{data["restored"]} geri yüklendi • {len(data["failed"])} hata'); status.set('Geri yükleme tamamlandı. Yeniden tarayın.')
                    messagebox.showinfo('Geri yükleme',summary.get()+'\n'+'\n'.join(f'{x["path"]}: {x["error"]}' for x in data['failed'][:5]))
                elif kind=='purge':
                    state['plan']=None; summary.set(f'{data["removed"]} kopya kalıcı silindi • {human(data["logical_bytes"])} mantıksal boyut • {len(data["failed"])} hata'); status.set('Kalıcı silme işlemi sona erdi.')
                    messagebox.showinfo('Silme',summary.get()+'\n'+'\n'.join(f'{x["path"]}: {x["error"]}' for x in data['failed'][:5]))
                elif kind=='cancel': status.set('Tarama iptal edildi; kaynak dosyalar değişmedi.')
                else: status.set('İşlem tamamlanamadı.'); messagebox.showerror('Video kopya temizliği',data)
                set_busy()
        app.after(100,poll)
    def on_close():
        if state['busy']:
            if messagebox.askyesno('Durdur','İşlemi güvenli biçimde durdurmak ister misiniz?'): state['cancel'].set()
            return
        app.destroy()
    set_busy(); app.protocol('WM_DELETE_WINDOW',on_close); app.after(100,poll); app.mainloop()
if __name__=='__main__': launch()
