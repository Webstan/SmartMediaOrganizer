# -*- coding: utf-8 -*-
"""Same-volume, no-overwrite media flattening with preview and undo."""
import csv
import datetime as dt
import json
import os
import queue
import stat
import sys
import threading
import time
import uuid
from pathlib import Path

from SmartMediaOrganizer import media_kind, is_link_or_junction, human, QUARANTINE_DIR, VIDEO_QUARANTINE_DIR, PHOTO_QUARANTINE_DIR, FACE_OUTPUT_DIR, clean_csv

OUTPUT_NAME = 'TOPLANAN_MEDYA'
CATEGORIES = {'Fotoğraf':'FOTOGRAFLAR','Video':'VIDEOLAR'}
FORMAT = 'SMO_FLATTEN_1'
JOURNAL_PREFIX = 'SMO_Duzlestirme_'

def key(name):
    # Conservative case-insensitive matching also on test systems.
    return str(name).casefold()

def absolute(path):
    return Path(os.path.abspath(os.fspath(path)))

def within(path, parent):
    try:
        return os.path.commonpath([os.path.normcase(str(path)),os.path.normcase(str(parent))]) == os.path.normcase(str(parent))
    except ValueError:
        return False

def safe_regular(path, st=None):
    if st is None: st=os.stat(path,follow_symlinks=False)
    if not stat.S_ISREG(st.st_mode): return False
    return not (os.name=='nt' and getattr(st,'st_file_attributes',0)&0x400)

def unique_name(name, occupied, reserved):
    p=Path(name)
    suffix=p.suffix
    stem=p.stem
    for i in range(1,10000000):
        tail=f'_{i:03d}{suffix}'
        # Leave room for the added suffix in a Windows filename.
        shortened=stem[:max(1, 200-len(tail))]
        candidate=shortened+tail
        if key(candidate) not in occupied and key(candidate) not in reserved:
            return candidate
    raise RuntimeError('Benzersiz dosya adı üretilemedi.')

def build_plan(root,target,cancel=None,progress=lambda n:None,separate=False):
    cancel=cancel or threading.Event()
    root,target=absolute(root),absolute(target)
    if separate: target=root
    if not root.is_dir() or is_link_or_junction(root): raise ValueError('Geçerli, fiziksel bir kaynak klasör seçin.')
    if any(q in root.parts or q in target.parts for q in (QUARANTINE_DIR,VIDEO_QUARANTINE_DIR,PHOTO_QUARANTINE_DIR,FACE_OUTPUT_DIR)):
        raise ValueError('Karantina klasörü kaynak veya hedef olarak kullanılamaz.')
    if target.exists():
        if not target.is_dir() or is_link_or_junction(target): raise ValueError('Hedef normal bir klasör olmalıdır.')
        target_parent=target
    else:
        target_parent=target.parent
        if not target_parent.is_dir() or is_link_or_junction(target_parent):
            raise ValueError('Hedefin üst klasörü mevcut olmalıdır.')
    category_paths={kind:target/name for kind,name in CATEGORIES.items()} if separate else {}
    for folder in category_paths.values():
        if os.path.lexists(folder) and (not folder.is_dir() or is_link_or_junction(folder)):
            raise ValueError(f'Kategori hedefi normal bir klasör olmalıdır: {folder}')
        if folder.exists() and folder.stat().st_dev!=root.stat().st_dev:
            raise ValueError(f'Kategori hedefi aynı diskte olmalıdır: {folder}')
    target_dev=target_parent.stat().st_dev
    if root.stat().st_dev!=target_dev:
        raise ValueError('Hedef kaynakla AYNI disk üzerinde olmalıdır. Büyük arşivler kopyalanmayacak.')
    sources=[]
    errors=[]
    def on_error(exc): errors.append({'source':str(getattr(exc,'filename',root)),'error':str(exc)})
    last=0
    for folder,dirs,names in os.walk(root,topdown=True,followlinks=False,onerror=on_error):
        if cancel.is_set(): raise InterruptedError('Planlama iptal edildi.')
        fpath=absolute(folder)
        # The destination is not input. If root==target, only its subfolders are input.
        if fpath==target and target!=root:
            dirs[:]=[]; continue
        dirs[:]=sorted((d for d in dirs if d not in (QUARANTINE_DIR,VIDEO_QUARANTINE_DIR,PHOTO_QUARANTINE_DIR,FACE_OUTPUT_DIR) and absolute(fpath/d)!=target
                         and not (separate and fpath==target and key(d) in {key(x) for x in CATEGORIES.values()})
                         and not is_link_or_junction(fpath/d)),key=key)
        if fpath==target and not separate: continue
        for name in sorted(names,key=key):
            if cancel.is_set(): raise InterruptedError('Planlama iptal edildi.')
            path=fpath/name
            kind=media_kind(path)
            if not kind: continue
            try:
                st=os.stat(path,follow_symlinks=False)
                if not safe_regular(path,st): continue
                if st.st_dev!=target_dev:
                    errors.append({'source':str(path),'error':'Farklı dosya sistemi; atlandı.'}); continue
                sources.append({'source':str(path),'name':name,'size':st.st_size,
                                'mtime':st.st_mtime_ns,'ctime':st.st_ctime_ns,'kind':kind})
            except OSError as e: errors.append({'source':str(path),'error':str(e)})
            now=time.monotonic()
            if now-last>.2: progress(len(sources)); last=now
    # Reserve original filenames in advance so generated suffixes don't steal
    # a legitimate file's original name later in traversal.
    buckets=list(CATEGORIES) if separate else ['all']
    reserved={bucket:set() for bucket in buckets}
    occupied={bucket:{} for bucket in buckets}
    for row in sources:
        reserved[row['kind'] if separate else 'all'].add(key(row['name']))
    for bucket in buckets:
        folder=category_paths[bucket] if separate else target
        if folder.exists():
            for p in folder.iterdir():
                try: size=p.stat(follow_symlinks=False).st_size if p.is_file() else None
                except OSError: size=None
                occupied[bucket][key(p.name)]=size
    rename_count=0
    for row in sources:
        bucket=row['kind'] if separate else 'all'
        names_taken=occupied[bucket]
        name=row['name']
        match=key(name)
        if match in names_taken:
            new_name=unique_name(name,names_taken,reserved[bucket])
            reason='Aynı ad, farklı boyut' if names_taken[match]!=row['size'] else 'Aynı ad ve boyut (içerik doğrulanmadı)'
            rename_count+=1
        else:
            new_name=name
            reason='Ad korunuyor'
        names_taken[key(new_name)]=row['size']
        row['target_name']=new_name
        if separate: row['target_folder']=CATEGORIES[bucket]
        row['reason']=reason
    progress(len(sources))
    return {'format':FORMAT,'root':str(root),'target':str(target),'files':sources,'errors':errors,'separate':separate,
            'total_bytes':sum(r['size'] for r in sources),'rename_count':rename_count}

def write_manifest(target,plan):
    target=absolute(target)
    target.mkdir(exist_ok=True)
    if is_link_or_junction(target): raise ValueError('Hedef bağlantı olamaz.')
    stem=JOURNAL_PREFIX+dt.datetime.now().strftime('%Y%m%d_%H%M%S')+'_'+uuid.uuid4().hex[:8]
    manifest=target/(stem+'.json')
    with manifest.open('x',encoding='utf-8') as f:
        json.dump(plan,f,ensure_ascii=False,indent=2)
        f.flush()
        os.fsync(f.fileno())
    return manifest, target/(stem+'_sonuc.jsonl')

def move_no_overwrite(source,dest):
    # Windows rename refuses existing destination. On POSIX, exclusive hard
    # link + unlink avoids os.rename's overwrite behavior and never copies bytes.
    if os.path.lexists(dest): raise FileExistsError('Hedef adı artık mevcut; üzerine yazılmadı.')
    if os.name=='nt':
        os.rename(source,dest)
    else:
        os.link(source,dest,follow_symlinks=False)
        try: os.unlink(source)
        except OSError:
            raise OSError('Kaynak kaldı; hedef kopyası da korunuyor. Elle kontrol edin.')

def validate_row(row,root,target,separate=False):
    src=absolute(row['source'])
    name=str(row['target_name'])
    if not name or Path(name).name!=name or name in ('.','..') or '/' in name or '\\' in name:
        raise ValueError('Geçersiz hedef adı.')
    if not within(src,root) or src==root or (within(target,root) and within(src,target) and root!=target):
        raise ValueError('Kaynak plan dışı.')
    if media_kind(src) is None or media_kind(name)!=media_kind(src):
        raise ValueError('Geçersiz medya türü.')
    if separate:
        expected_folder=CATEGORIES.get(media_kind(src))
        if root!=target or row.get('target_folder')!=expected_folder:
            raise ValueError('Geçersiz kategori hedefi.')
        dest=target/expected_folder/name
        if any(within(src,target/f) for f in CATEGORIES.values()):
            raise ValueError('Kaynak zaten kategori klasöründe.')
    else:
        dest=target/name
    if absolute(dest)==src: raise ValueError('Kaynak ve hedef aynı.')
    return src,dest

def destination_label(row):
    return str(Path(row['target_folder'])/row['target_name']) if row.get('target_folder') else row['target_name']

def execute_plan(plan,cancel=None,progress=lambda n,total:None):
    cancel=cancel or threading.Event()
    root,target=absolute(plan['root']),absolute(plan['target'])
    if plan.get('format')!=FORMAT or not root.is_dir() or is_link_or_junction(root): raise ValueError('Geçersiz kaynak planı.')
    if target.exists() and (not target.is_dir() or is_link_or_junction(target)): raise ValueError('Hedef geçersiz.')
    target_parent=target if target.exists() else target.parent
    if root.stat().st_dev!=target_parent.stat().st_dev: raise ValueError('Kaynak ve hedef farklı disklerde.')
    rows=plan['files']
    if not rows: raise ValueError('Taşınacak medya bulunamadı.')
    separate=plan.get('separate',False)
    if separate and root!=target: raise ValueError('Ayırma hedefi kaynak klasör olmalıdır.')
    if separate:
        for folder in CATEGORIES.values():
            path=target/folder
            if os.path.lexists(path) and (not path.is_dir() or is_link_or_junction(path)):
                raise ValueError(f'Kategori hedefi normal klasör olmalı: {path}')
    manifest,journal=write_manifest(target,plan)
    target_dev=target.stat().st_dev
    if separate:
        for folder in CATEGORIES.values():
            path=target/folder
            path.mkdir(exist_ok=True)
            if is_link_or_junction(path) or path.stat().st_dev!=target_dev:
                raise ValueError(f'Kategori hedefi bağlantı veya farklı disk: {path}')
    moved=[]; failures=[]
    with journal.open('x',encoding='utf-8') as log:
        for i,row in enumerate(rows):
            if cancel.is_set(): break
            try:
                src,dst=validate_row(row,root,target,separate)
                if separate and (not dst.parent.is_dir() or is_link_or_junction(dst.parent) or dst.parent.stat().st_dev!=target_dev):
                    raise OSError('Kategori hedefi değişti.')
                st=os.stat(src,follow_symlinks=False)
                if not safe_regular(src,st) or (st.st_size,st.st_mtime_ns,st.st_ctime_ns)!=(row['size'],row['mtime'],row['ctime']):
                    raise OSError('Dosya planlamadan sonra değişmiş; yeniden planlayın.')
                if st.st_dev!=target_dev: raise OSError('Farklı dosya sistemi; atlandı.')
                log.write(json.dumps({'index':i,'status':'started'},ensure_ascii=False)+'\n')
                log.flush()
                move_no_overwrite(src,dst)
                moved.append(str(src))
                record={'index':i,'status':'moved','source':str(src),'target':str(dst)}
            except (OSError,ValueError,KeyError,TypeError) as e:
                failures.append({'source':row.get('source','?'),'error':str(e)})
                record={'index':i,'status':'failed',**failures[-1]}
            log.write(json.dumps(record,ensure_ascii=False)+'\n')
            log.flush()
            progress(i+1,len(rows))
    return {'manifest':str(manifest),'journal':str(journal),'moved':len(moved),
            'failed':len(failures),'failures':failures,'cancelled':cancel.is_set(),'remaining':len(rows)-len(moved)-len(failures)}

def restore_plan(manifest,cancel=None,progress=lambda n,total:None):
    cancel=cancel or threading.Event()
    manifest=absolute(manifest)
    if not manifest.name.startswith(JOURNAL_PREFIX) or manifest.suffix.lower()!='.json':
        raise ValueError('SMO_Duzlestirme_...json geri yükleme planını seçin.')
    plan=json.loads(manifest.read_text(encoding='utf-8'))
    if plan.get('format')!=FORMAT: raise ValueError('Geçersiz plan biçimi.')
    root,target=absolute(plan['root']),absolute(plan['target'])
    if target!=manifest.parent or not target.is_dir() or is_link_or_junction(target):
        raise ValueError('Kayıt özgün hedef klasörde bulunmalıdır.')
    rows=plan['files']
    journal=manifest.with_name(manifest.stem+'_sonuc.jsonl')
    if not journal.is_file():
        raise ValueError('İşlem sonuç kaydı bulunamadı. Geri yükleme için JSON ve JSONL dosyaları aynı klasörde olmalıdır.')
    status={}
    with journal.open(encoding='utf-8') as f:
        for line in f:
            try:
                entry=json.loads(line)
                if isinstance(entry.get('index'),int) and 0<=entry['index']<len(rows):
                    status[entry['index']]=entry.get('status')
            except (ValueError,AttributeError): continue
    restored=0; skipped=0; failures=[]
    for i,row in enumerate(rows):
        if cancel.is_set(): break
        try:
            if status.get(i) not in ('started','moved'):
                skipped+=1; continue
            src,dst=validate_row(row,root,target,plan.get('separate',False))
            if plan.get('separate',False) and is_link_or_junction(dst.parent):
                raise OSError('Kategori klasörü bağlantı oldu.')
            if not os.path.lexists(dst):
                skipped+=1; continue
            if os.path.lexists(src):
                # A planned item that never moved, or new file at original location.
                failures.append({'source':str(src),'error':'Orijinal yol mevcut; üzerine yazılmadı.'})
                continue
            st=os.stat(dst,follow_symlinks=False)
            if not safe_regular(dst,st) or (st.st_size,st.st_mtime_ns)!=(row['size'],row['mtime']):
                raise OSError('Toplanan dosya değişmiş; geri taşınmadı.')
            if not src.parent.is_dir() or is_link_or_junction(src.parent):
                raise OSError('Orijinal üst klasör mevcut değil veya bağlantı.')
            if src.parent.stat().st_dev!=st.st_dev: raise OSError('Farklı dosya sistemi.')
            move_no_overwrite(dst,src)
            restored+=1
        except (OSError,ValueError,KeyError,TypeError) as e:
            failures.append({'source':row.get('source','?'),'error':str(e)})
        finally: progress(i+1,len(rows))
    return {'restored':restored,'skipped':skipped,'failed':len(failures),'failures':failures,'cancelled':cancel.is_set()}

def export_plan(plan,filename):
    if Path(filename).suffix.lower()!='.csv': raise ValueError('Rapor .csv uzantılı olmalıdır.')
    with open(filename,'w',encoding='utf-8-sig',newline='') as f:
        writer=csv.writer(f,delimiter=';')
        writer.writerow(['Kaynak','Hedef adı','Boyut (bayt)','İşlem'])
        for r in plan['files']:
            writer.writerow([clean_csv(r['source']),clean_csv(destination_label(r)),r['size'],clean_csv(r['reason'])])

def launch(separate=False):
    import tkinter as tk
    from tkinter import ttk,filedialog,messagebox
    app=tk.Tk()
    app.title('Smart Media Organizer | '+('Fotoğraf ve video ayır' if separate else 'Tek klasöre topla')+' • v0.4')
    app.geometry('1140x700'); app.minsize(760,540)
    app.configure(bg='#f2f5f8')
    style=ttk.Style(app); style.theme_use('clam')
    style.configure('TFrame',background='#f2f5f8')
    style.configure('TLabel',background='#f2f5f8',foreground='#24354a',font=('Segoe UI',10))
    style.configure('TButton',padding=8,font=('Segoe UI',10))
    style.configure('Accent.TButton',background='#187d85',foreground='white',font=('Segoe UI',10,'bold'))
    style.map('Accent.TButton',background=[('active','#12666c'),('disabled','#9ab7b9')])
    style.configure('Treeview',rowheight=28,font=('Segoe UI',9),background='white',fieldbackground='white')
    style.configure('Treeview.Heading',font=('Segoe UI',9,'bold'),background='#dde5ec')
    header=tk.Frame(app,bg='#142a40',padx=20,pady=15); header.pack(fill='x')
    tk.Label(header,text='FOTOĞRAF VE VİDEO AYIR' if separate else 'TEK KLASÖRE TOPLA',bg='#142a40',fg='white',font=('Segoe UI',19,'bold')).pack(anchor='w')
    tk.Label(header,text='Yerel arşiv • Aynı disk üzerinde taşıma • Dosya üzerine yazılmaz',bg='#142a40',fg='#bfd3e1',font=('Segoe UI',10)).pack(anchor='w',pady=(3,0))
    body=ttk.Frame(app,padding=(18,14)); body.pack(fill='both',expand=True)
    pathbar=ttk.Frame(body); pathbar.pack(fill='x')
    source=tk.StringVar(); target=tk.StringVar()
    state={'plan':None,'busy':False,'cancel':None}
    messages=queue.Queue()
    def choose_source():
        path=filedialog.askdirectory(title='Arşivin en üst klasörünü seçin')
        if path: source.set(path); target.set(path if separate else str(Path(path)/OUTPUT_NAME))
    def choose_target():
        path=filedialog.askdirectory(title='Aynı diskten hedef klasörü seçin')
        if path: target.set(path)
    ttk.Label(pathbar,text='Kaynak (en üst klasör)').grid(row=0,column=0,sticky='w',padx=(0,8))
    a=ttk.Entry(pathbar,textvariable=source); a.grid(row=0,column=1,sticky='ew',pady=4)
    sa=ttk.Button(pathbar,text='Klasör seç',command=choose_source); sa.grid(row=0,column=2,padx=(8,0),pady=4)
    ttk.Label(pathbar,text='Ayırma üst klasörü' if separate else 'Tek hedef klasör').grid(row=1,column=0,sticky='w',padx=(0,8))
    b=ttk.Entry(pathbar,textvariable=target); b.grid(row=1,column=1,sticky='ew',pady=4)
    sb=ttk.Button(pathbar,text='Hedef değiştir',command=choose_target); sb.grid(row=1,column=2,padx=(8,0),pady=4)
    pathbar.columnconfigure(1,weight=1)
    controls=ttk.Frame(body); controls.pack(fill='x',pady=(9,9))
    status=tk.StringVar(value='1. Kaynak klasörü seçin.  2. Planı oluşturun.  3. Kontrol edip taşıyın.')
    summary=tk.StringVar(value='Henüz plan oluşturulmadı.')
    bar=ttk.Progressbar(body,mode='determinate')
    def set_busy(value):
        state['busy']=value
        for w in (a,b,sa,sb,plan_btn,restore_btn): w.configure(state='disabled' if value or (separate and w in (b,sb)) else 'normal')
        for w in (move_btn,export_btn): w.configure(state='normal' if not value and state['plan'] and state['plan']['files'] else 'disabled')
        stop_btn.configure(state='normal' if value else 'disabled')
    def start_plan():
        if not source.get().strip() or not target.get().strip():
            messagebox.showinfo('Medya Düzleştirme','Kaynak ve hedef klasörleri belirtin.'); return
        state['plan']=None; state['cancel']=threading.Event(); set_busy(True)
        tree.delete(*tree.get_children()); summary.set('Plan hesaplanıyor…')
        bar.configure(mode='indeterminate'); bar.start(12)
        src,dst=source.get(),source.get() if separate else target.get()
        if separate: target.set(src)
        def work():
            try: messages.put(('plan',build_plan(src,dst,state['cancel'],lambda n:messages.put(('scan_progress',n)),separate=separate)))
            except Exception as e: messages.put(('error',str(e)))
        threading.Thread(target=work,daemon=True).start()
    def move():
        plan=state['plan']
        if not plan or not plan['files']: return
        if plan['root']!=str(absolute(source.get())) or plan['target']!=str(absolute(target.get())):
            messagebox.showerror('Medya Düzleştirme','Klasör bilgileri değişti; yeniden plan oluşturun.'); return
        count=len(plan['files']); altered=plan['rename_count']
        if not messagebox.askyesno('Taşımayı onayla',f'{count:,} medya dosyası ({human(plan["total_bytes"])}) aynı diskte bu klasöre taşınacak:\n\n{plan["target"]}\n\n{altered:,} isim çakışması yeniden adlandırılacak. Mevcut dosyaların üzerine yazılmaz. Kaynak klasörler silinmez. Geri yükleme kaydı oluşturulur.\n\nDevam edilsin mi?'):
            return
        state['cancel']=threading.Event(); set_busy(True)
        bar.stop(); bar.configure(mode='determinate',maximum=count,value=0)
        def work():
            try: messages.put(('moved',execute_plan(plan,state['cancel'],lambda n,t:messages.put(('move_progress',(n,t))) if n%25==0 or n==t else None)))
            except Exception as e: messages.put(('error',str(e)))
        threading.Thread(target=work,daemon=True).start()
    def restore():
        manifest=filedialog.askopenfilename(title='İşlem geri yükleme kaydını seçin',filetypes=[('SMO plan dosyası','*.json')])
        if not manifest: return
        if not messagebox.askyesno('Geri yükleme','Seçilen işlemde taşınan dosyalar mümkünse eski konumlarına taşınacak. Var olan dosyaların üzerine yazılmaz. Devam edilsin mi?'): return
        state['cancel']=threading.Event(); set_busy(True)
        def work():
            try: messages.put(('restored',restore_plan(manifest,state['cancel'],lambda n,t:messages.put(('move_progress',(n,t))) if n%25==0 or n==t else None)))
            except Exception as e: messages.put(('error',str(e)))
        threading.Thread(target=work,daemon=True).start()
    def save_csv():
        filename=filedialog.asksaveasfilename(title='Taşıma planını CSV kaydet',defaultextension='.csv',filetypes=[('CSV','*.csv')],initialfile='medya_duzlestirme_plani.csv')
        if filename and state['plan']:
            try: export_plan(state['plan'],filename); messagebox.showinfo('Rapor','CSV plan raporu kaydedildi.')
            except Exception as e: messagebox.showerror('Rapor',str(e))
    plan_btn=ttk.Button(controls,text='1. Planı oluştur',style='Accent.TButton',command=start_plan); plan_btn.pack(side='left')
    move_btn=ttk.Button(controls,text='2. Fotoğraf ve videoları ayır' if separate else '2. Tek klasöre taşı',command=move); move_btn.pack(side='left',padx=6)
    export_btn=ttk.Button(controls,text='CSV planı',command=save_csv); export_btn.pack(side='left')
    restore_btn=ttk.Button(controls,text='İşlemi geri al',command=restore); restore_btn.pack(side='right')
    stop_btn=ttk.Button(controls,text='Durdur',command=lambda:state['cancel'].set() if state['cancel'] else None); stop_btn.pack(side='right',padx=6)
    bar.pack(fill='x'); ttk.Label(body,textvariable=status,wraplength=1000).pack(fill='x',pady=(4,10))
    ttk.Label(body,textvariable=summary,font=('Segoe UI',12,'bold')).pack(anchor='w',pady=(0,6))
    panel=ttk.Frame(body); panel.pack(fill='both',expand=True)
    cols=('source','destination','size','reason')
    tree=ttk.Treeview(panel,columns=cols,show='headings')
    for c,t,w in zip(cols,('Kaynak dosya','Hedef dosya adı','Boyut','İşlem'),(480,235,100,230)):
        tree.heading(c,text=t); tree.column(c,width=w,minwidth=75,stretch=c=='source')
    y=ttk.Scrollbar(panel,orient='vertical',command=tree.yview); x=ttk.Scrollbar(panel,orient='horizontal',command=tree.xview)
    tree.configure(yscrollcommand=y.set,xscrollcommand=x.set)
    y.pack(side='right',fill='y'); x.pack(side='bottom',fill='x'); tree.pack(fill='both',expand=True)
    tree.tag_configure('rename',background='#fff2cd')
    ttk.Label(body,text='Aynı isim ve boyut dahi olsa içerik doğrulanmadan hiçbir dosya silinmez. Çakışmada _001, _002… eklenir.',wraplength=1000).pack(anchor='w',pady=(8,0))
    def poll():
        while True:
            try: kind,data=messages.get_nowait()
            except queue.Empty: break
            if kind=='scan_progress': status.set(f'Plan hazırlanıyor: {data:,} medya dosyası bulundu.')
            elif kind=='move_progress':
                n,t=data; bar.stop(); bar.configure(mode='determinate',maximum=max(1,t),value=n); status.set(f'İşleniyor: {n:,} / {t:,}')
            else:
                bar.stop(); bar.configure(mode='determinate',maximum=100,value=100 if kind!='error' else 0)
                if kind=='plan':
                    state['plan']=data
                    tree.delete(*tree.get_children())
                    for r in data['files'][:2000]:
                        tree.insert('','end',values=(r['source'],destination_label(r),human(r['size']),r['reason']),tags=('rename',) if r['reason']!='Ad korunuyor' else ())
                    summary.set(f'{len(data["files"]):,} medya • {human(data["total_bytes"])} • {data["rename_count"]:,} yeniden adlandırma • {len(data["errors"]):,} tarama hatası')
                    status.set('Plan hazır. '+('İlk 2.000 satır görüntüleniyor; tümü CSV raporunda.' if len(data['files'])>2000 else 'Tüm plan listeleniyor.'))
                elif kind=='moved':
                    state['plan']=None; tree.delete(*tree.get_children())
                    summary.set(f'{data["moved"]:,} taşındı • {data["failed"]:,} hata • {data["remaining"]:,} bekleyen')
                    status.set('İşlem durduruldu.' if data['cancelled'] else 'İşlem tamamlandı.')
                    messagebox.showinfo('Taşıma sonucu',f'{data["moved"]:,} medya taşındı; {data["failed"]:,} hata; {data["remaining"]:,} bekleyen.\n\nGeri yükleme kaydı:\n{data["manifest"]}\n\nAyrıntılı sonuç:\n{data["journal"]}')
                elif kind=='restored':
                    state['plan']=None; tree.delete(*tree.get_children())
                    summary.set(f'{data["restored"]:,} geri yüklendi • {data["failed"]:,} hata')
                    status.set('Geri yükleme tamamlandı. Gerekirse yeniden plan oluşturun.')
                    extra='\n'.join(f'{r["source"]}: {r["error"]}' for r in data['failures'][:5])
                    messagebox.showinfo('Geri yükleme',summary.get()+'\n'+extra)
                else:
                    status.set('İşlem tamamlanamadı.'); messagebox.showerror('Medya Düzleştirme',data)
                state['cancel']=None; set_busy(False)
        app.after(100,poll)
    def close():
        if state['busy']:
            if messagebox.askyesno('Durdur','İşlemi güvenli biçimde durdurmak ister misiniz?'):
                state['cancel'].set()
            return
        app.destroy()
    set_busy(False); app.protocol('WM_DELETE_WINDOW',close); app.after(100,poll); app.mainloop()

if __name__=='__main__': launch('--ayir' in sys.argv)
