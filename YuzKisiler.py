# -*- coding: utf-8 -*-
"""Local face detection, editable person groups and non-destructive folders."""
import csv
import datetime as dt
import hashlib
import json
import math
import os
import queue
import re
import shutil
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from collections import defaultdict
from SmartMediaOrganizer import (DATA_DIR,media_kind,QUARANTINE_DIR,VIDEO_QUARANTINE_DIR,
    PHOTO_QUARANTINE_DIR,FACE_OUTPUT_DIR,is_link_or_junction,human,open_file,clean_csv)
from Duzlestir import absolute,within
from VideoKopya import signature,valid_file,check_cancel
from YuzModelKur import paths,verify_all,install
try:
    import numpy as np
    from PIL import Image,ImageOps,ImageTk,ImageDraw
except ImportError:np=Image=ImageOps=ImageTk=ImageDraw=None
try:import cv2
except ImportError:cv2=None

OUTPUT=FACE_OUTPUT_DIR
CACHE=DATA_DIR/'face_index.sqlite3'
MODEL_VERSION='yunet2023mar-sface2021dec-max1280-v1'
PRESETS={'Sıkı':.57,'Dengeli':.50,'Geniş':.43}
SKIP=(OUTPUT,QUARANTINE_DIR,VIDEO_QUARANTINE_DIR,PHOTO_QUARANTINE_DIR)

def db_connect(path=CACHE):
    p=Path(path);p.parent.mkdir(parents=True,exist_ok=True)
    db=sqlite3.connect(p,timeout=30)
    db.execute('PRAGMA journal_mode=WAL')
    db.executescript("""CREATE TABLE IF NOT EXISTS photos (
      path TEXT PRIMARY KEY, sig TEXT NOT NULL, model TEXT NOT NULL, faces TEXT NOT NULL);
      CREATE TABLE IF NOT EXISTS labels (face_key TEXT PRIMARY KEY, label TEXT NOT NULL);""")
    return db

def face_sig(sig):
    return [sig[i] for i in (0,1,3,4)]

def face_key(path,sig,i):
    return hashlib.sha256(json.dumps([path,face_sig(sig),MODEL_VERSION,i],ensure_ascii=False).encode()).hexdigest()

def unit(v):
    x=np.asarray(v,dtype=np.float32)
    norm=float(np.linalg.norm(x))
    if norm<1e-10 or not np.isfinite(norm):raise ValueError('Geçersiz yüz vektörü.')
    return x/norm

class FaceEngine:
    def __init__(self):
        if np is None or Image is None or cv2 is None or not hasattr(cv2,'FaceDetectorYN') or not hasattr(cv2,'FaceRecognizerSF'):
            raise RuntimeError('Yüz bileşenleri kurulu değil. YUZ_KUR.bat dosyasını çalıştırın.')
        if not verify_all():raise RuntimeError('Yüz modelleri eksik veya bozuk. Yüz modellerini hazırla düğmesini kullanın.')
        detector,recognizer=paths()
        self.det=cv2.FaceDetectorYN.create(str(detector),'',(320,320),.86,.3,5000)
        self.rec=cv2.FaceRecognizerSF.create(str(recognizer),'')
    def extract(self,path):
        with Image.open(path) as im:
            try:im.draft('RGB',(1280,1280))
            except Exception:pass
            im=ImageOps.exif_transpose(im);im.thumbnail((1280,1280))
            rgb=np.ascontiguousarray(np.asarray(im.convert('RGB')))
        bgr=cv2.cvtColor(rgb,cv2.COLOR_RGB2BGR);h,w=bgr.shape[:2]
        if min(h,w)<24:return []
        self.det.setInputSize((w,h))
        _,faces=self.det.detect(bgr)
        if faces is None:return []
        result=[]
        # Deterministic ordering, separate faces in a photo.
        for row in sorted(faces,key=lambda r:(round(float(r[0]),2),round(float(r[1]),2),-float(r[14]))):
            x,y,bw,bh=[float(v) for v in row[:4]]
            if min(bw,bh)<20:continue
            try:
                aligned=self.rec.alignCrop(bgr,row)
                emb=unit(self.rec.feature(aligned).reshape(-1))
                box=[max(0,min(1,x/w)),max(0,min(1,y/h)),max(0,min(1,(x+bw)/w)),max(0,min(1,(y+bh)/h))]
                if box[2]<=box[0] or box[3]<=box[1]:continue
                result.append({'box':box,'score':float(row[14]),'embedding':emb.tolist()})
            except (cv2.error,ValueError):continue
        return result

def scan_faces(root,db_path=CACHE,cancel=None,progress=lambda e:None,engine=None):
    if np is None:raise RuntimeError('NumPy kurulmalıdır.')
    cancel=cancel or threading.Event();root=absolute(root)
    if not root.is_dir() or is_link_or_junction(root) or any(x in root.parts for x in SKIP):raise ValueError('Geçerli bir kaynak fotoğraf klasörü seçin.')
    engine=engine or FaceEngine();db=db_connect(db_path)
    faces=[];count=hits=empty=0;errors=[];last=0.0
    try:
        labels=dict(db.execute('SELECT face_key,label FROM labels'))
        def err(e):errors.append({'path':str(getattr(e,'filename',root)),'error':str(e)})
        for folder,dirs,names in os.walk(root,topdown=True,followlinks=False,onerror=err):
            check_cancel(cancel)
            dirs[:]=[d for d in dirs if d not in SKIP and not is_link_or_junction(Path(folder)/d)]
            for name in names:
                check_cancel(cancel);p=absolute(Path(folder)/name)
                if media_kind(p)!='Fotoğraf':continue
                try:
                    sig=signature(valid_file(p));sigj=json.dumps(face_sig(sig))
                    cached=db.execute('SELECT faces FROM photos WHERE path=? AND sig=? AND model=?',(str(p),sigj,MODEL_VERSION)).fetchone()
                    if cached:
                        detected=json.loads(cached[0]);hits+=1
                    else:
                        detected=engine.extract(p)
                        valid_file(p,sig)
                        db.execute('INSERT OR REPLACE INTO photos VALUES(?,?,?,?)',(str(p),sigj,MODEL_VERSION,json.dumps(detected)))
                    for i,item in enumerate(detected):
                        key=face_key(str(p),sig,i)
                        faces.append({'key':key,'path':str(p),'sig':sig,'box':item['box'],'score':item['score'],
                                      'embedding':item['embedding'],'label':labels.get(key,'')})
                    count+=1
                    if not detected:empty+=1
                    if count%100==0:db.commit()
                except Exception as e:
                    errors.append({'path':str(p),'error':str(e)})
                now=time.monotonic()
                if now-last>.20:
                    progress({'stage':'Yüz analizi','photos':count,'faces':len(faces),'cached':hits,'errors':len(errors)});last=now
        db.commit()
        return {'root':str(root),'faces':faces,'photos':count,'cache_hits':hits,'no_face':empty,'errors':errors}
    finally:db.close()

def cluster_faces(faces,preset='Dengeli',cancel=None,progress=lambda e:None):
    if np is None:raise RuntimeError('NumPy gerekli.')
    cancel=cancel or threading.Event();threshold=PRESETS[preset]
    if not faces:return []
    dimension=len(faces[0]['embedding'])
    # Preallocated unit centroid matrix keeps search vectorized.
    vectors=np.zeros((len(faces),dimension),dtype=np.float32)
    anchors=np.zeros_like(vectors);sums=np.zeros_like(vectors)
    groups=[];named={}
    def append(index,face,v):
        g=groups[index];g['faces'].append(face);g['photos'].add(face['path'])
        sums[index]+=v;vectors[index]=unit(sums[index])
    def create(face,v,label=''):
        idx=len(groups);groups.append({'label':label,'faces':[],'photos':set()})
        anchors[idx]=v;append(idx,face,v)
        return idx
    # Persisted names are manual tags; never infer a person's real-world name.
    manual=[f for f in faces if f.get('label')]
    unknown=[f for f in faces if not f.get('label')]
    manual.sort(key=lambda f:(f['label'].casefold(),-f['score'],f['key']))
    for face in manual:
        check_cancel(cancel);v=unit(face['embedding']);name=face['label'].strip()
        if name.casefold() in named:append(named[name.casefold()],face,v)
        else:named[name.casefold()]=create(face,v,name)
    # Start with high-confidence detections; avoid transitive chains and
    # ambiguous assignments. Two detected people in one photo are not
    # automatically combined into the same cluster.
    unknown.sort(key=lambda f:(-f['score'],-(f['box'][2]-f['box'][0])*(f['box'][3]-f['box'][1]),f['key']))
    for i,face in enumerate(unknown):
        check_cancel(cancel);v=unit(face['embedding']);k=len(groups)
        if k:
            sims=vectors[:k]@v;anchor_sims=anchors[:k]@v
            candidates=np.flatnonzero((sims>=threshold)&(anchor_sims>=threshold-.035))
            candidates=[int(x) for x in candidates if face['path'] not in groups[int(x)]['photos']]
            candidates.sort(key=lambda x:float(sims[x]),reverse=True)
            if candidates and (len(candidates)==1 or float(sims[candidates[0]]-sims[candidates[1]])>=.025):
                append(candidates[0],face,v)
            else:create(face,v)
        else:create(face,v)
        if i%100==0 or i==len(unknown)-1:progress({'stage':'Kişi grupları','done':i+1,'total':len(unknown)})
    groups.sort(key=lambda g:(not bool(g['label']),g['label'].casefold(),-len(g['photos']),min(f['key'] for f in g['faces'])))
    for i,g in enumerate(groups,1):
        g['id']=f'{i:04d}'
        g['photos']=sorted(g['photos'],key=str.casefold)
        g['confirmed']=sum(bool(f.get('label')) and f['label'].casefold()==g['label'].casefold() for f in g['faces'])
        g['faces'].sort(key=lambda f:(not bool(f.get('label')),-f['score'],f['path'].casefold()))
    return groups

def set_labels(faces,label,db_path=CACHE):
    label=label.strip()
    if not label:raise ValueError('Bir kişi adı girin.')
    if len(label)>100:raise ValueError('Kişi adı çok uzun.')
    db=db_connect(db_path)
    try:
        db.executemany('INSERT OR REPLACE INTO labels VALUES(?,?)',((f['key'],label) for f in faces))
        db.commit()
        for f in faces:f['label']=label
    finally:db.close()

def safe_folder(name):
    name=re.sub(r'[<>:"/\\|?*\x00-\x1f]','_',str(name)).strip(' .')
    name=name[:100].rstrip(' .')
    if not name:name='Kisi'
    if name.split('.')[0].upper() in {'CON','PRN','AUX','NUL',*[f'COM{i}' for i in range(1,10)],*[f'LPT{i}' for i in range(1,10)]}:name='Kisi_'+name
    return name

def make_export_plan(result,groups,include_unnamed=False,include_unconfirmed=False):
    """One source can be in several folders. Named confirmed tags by default."""
    root=absolute(result['root']);folders={};taken={}
    for g in groups:
        if not g['label'] and not include_unnamed:continue
        label=g['label'] or f'Kisi_{g["id"]}_{min(f["key"] for f in g["faces"])[:8]}'
        name=safe_folder(label)
        # Prevent different names that sanitize to the same Windows folder.
        n=1;base=name
        while name.casefold() in taken and taken[name.casefold()]!=label.casefold():
            name=f'{base}_{n:03d}';n+=1
        taken[name.casefold()]=label.casefold()
        entries=folders.setdefault(name,{})
        for face in g['faces']:
            if g['label'] and not include_unconfirmed and face.get('label','').casefold()!=g['label'].casefold():continue
            p=face['path']
            if p not in entries:entries[p]=face['sig']
    return {'root':str(root),'target':str(root/OUTPUT),'folders':{k:v for k,v in folders.items() if v},
            'count':sum(len(v) for v in folders.values()),'logical_bytes':sum(sig[0] for v in folders.values() for sig in v.values())}

def validate_export_source(path,sig):
    st=valid_file(path)
    if face_sig(signature(st))!=face_sig(sig):raise OSError('Kaynak fotoğraf değişmiş.')
    return st

def export_folders(plan,mode='link',cancel=None,progress=lambda n,t:None):
    cancel=cancel or threading.Event();root=absolute(plan['root']);target=root/OUTPUT
    if mode not in ('link','copy'):raise ValueError('Geçersiz klasörleme yöntemi.')
    if not root.is_dir() or is_link_or_junction(root):raise ValueError('Kaynak klasör artık geçerli değil.')
    if os.path.lexists(target) and (not target.is_dir() or is_link_or_junction(target)):raise ValueError('Kişiler hedefi normal klasör olmalıdır.')
    target.mkdir(exist_ok=True)
    # Append audit rows; previous copy exports can be reused when still unchanged.
    logpath=target/'_smo_klasorleme.jsonl'
    prior={}
    if logpath.is_file() and not is_link_or_junction(logpath):
        with logpath.open(encoding='utf-8') as f:
            for line in f:
                try:
                    r=json.loads(line)
                    if r.get('status')=='created':prior[(r['folder'].casefold(),r['source'],r['mode'])]=r
                except (ValueError,KeyError,TypeError):pass
    if os.path.lexists(logpath) and is_link_or_junction(logpath):raise ValueError('İşlem kaydı bağlantı olamaz.')
    created=skipped=processed=0;failed=[];total=plan['count']
    with logpath.open('a',encoding='utf-8') as log:
        for folder,entries in plan['folders'].items():
            if cancel.is_set():break
            if folder!=safe_folder(folder) or Path(folder).name!=folder:raise ValueError('Geçersiz kişi klasörü.')
            destdir=target/folder
            if os.path.lexists(destdir) and (not destdir.is_dir() or is_link_or_junction(destdir)):
                for p in entries:failed.append({'path':p,'error':'Kişi klasörü geçersiz.'})
                processed+=len(entries);progress(processed,total);continue
            destdir.mkdir(exist_ok=True)
            occupied={p.name.casefold():p for p in destdir.iterdir()}
            for p,sig in entries.items():
                if cancel.is_set():break
                try:
                    src=absolute(p)
                    if not within(src,root) or within(src,target) or media_kind(src)!='Fotoğraf':raise ValueError('Geçersiz kaynak fotoğrafı.')
                    st=validate_export_source(src,sig)
                    old=prior.get((folder.casefold(),p,mode))
                    if old and old.get('sig')==sig:
                        olddst=destdir/old.get('name','')
                        if olddst.parent==destdir and olddst.is_file() and not is_link_or_junction(olddst):
                            ds=olddst.stat()
                            if (mode=='link' and os.path.samefile(src,olddst)) or (mode=='copy' and ds.st_size==st.st_size and ds.st_mtime_ns==st.st_mtime_ns):
                                skipped+=1;continue
                    basename=src.name;stem=src.stem;ext=src.suffix;i=0;name=basename
                    while name.casefold() in occupied:
                        olddst=occupied[name.casefold()]
                        if mode=='link' and olddst.is_file() and not is_link_or_junction(olddst) and os.path.samefile(src,olddst):
                            skipped+=1;name=None;break
                        i+=1;name=f'{stem[:190]}_{i:03d}{ext}'
                    if name is None:continue
                    dst=destdir/name
                    if mode=='link':
                        if destdir.stat().st_dev!=st.st_dev:raise OSError('Sabit bağlantı için aynı disk gerekir.')
                        os.link(src,dst,follow_symlinks=False)
                    else:
                        did_create=False
                        try:
                            with open(src,'rb') as a,open(dst,'xb') as b:
                                did_create=True
                                while True:
                                    check_cancel(cancel);chunk=a.read(4*1024*1024)
                                    if not chunk:break
                                    b.write(chunk)
                            validate_export_source(src,sig);shutil.copystat(src,dst)
                        except BaseException:
                            if did_create:
                                try:dst.unlink()
                                except OSError:pass
                            raise
                    occupied[name.casefold()]=dst;created+=1
                    log.write(json.dumps({'status':'created','source':p,'folder':folder,'name':name,'sig':sig,'mode':mode},ensure_ascii=False)+'\n');log.flush()
                except InterruptedError:
                    if cancel.is_set():break
                    failed.append({'path':p,'error':'İşlem kesildi.'})
                except (OSError,ValueError,TypeError,KeyError) as e:
                    failed.append({'path':p,'error':str(e)})
                finally:
                    processed+=1;progress(processed,total)
    return {'folder':str(target),'created':created,'skipped':skipped,'failed':failed,'cancelled':cancel.is_set()}

def export_csv(groups,filename):
    if Path(filename).suffix.lower()!='.csv':raise ValueError('CSV uzantısı gerekli.')
    with open(filename,'w',encoding='utf-8-sig',newline='') as f:
        w=csv.writer(f,delimiter=';');w.writerow(['Kişi grubu','Kişi adı','Fotoğraf','Etiket onaylı','Yüz bulma güveni'])
        for g in groups:
            for face in g['faces']:
                w.writerow([g['id'],clean_csv(g['label']),clean_csv(face['path']),bool(face['label']),round(face['score'],3)])

def launch():
    import tkinter as tk
    from tkinter import ttk,filedialog,messagebox,simpledialog
    app=tk.Tk();app.title('Smart Media Organizer | Kişiler ve yüzler • v0.9')
    app.geometry('1280x820');app.minsize(900,620);app.configure(bg='#f2f5f8')
    if Image is None or cv2 is None:
        messagebox.showinfo('Yüz tanıma','Yüz analiz bileşenleri eksik. Python kaynak sürümünde YUZ_KUR.bat çalıştırın; EXE sürümündeyseniz paketi tekrar indirin.');app.destroy();return
    style=ttk.Style(app);style.theme_use('clam')
    style.configure('TFrame',background='#f2f5f8')
    style.configure('TLabel',background='#f2f5f8',foreground='#25354a',font=('Segoe UI',10))
    style.configure('TButton',padding=7,font=('Segoe UI',10))
    style.configure('Accent.TButton',background='#187d85',foreground='white',font=('Segoe UI',10,'bold'))
    style.configure('Treeview',rowheight=28,font=('Segoe UI',9),background='white',fieldbackground='white')
    style.configure('Treeview.Heading',font=('Segoe UI',9,'bold'),background='#dde5ec')
    top=tk.Frame(app,bg='#142a40',padx=18,pady=14);top.pack(fill='x')
    tk.Label(top,text='KİŞİLER VE YÜZLER',bg='#142a40',fg='white',font=('Segoe UI',19,'bold')).pack(anchor='w')
    tk.Label(top,text='Yerel yüz grupları • Manuel kişi adı • Fotoğrafları değiştirmeden kişi klasörleri',bg='#142a40',fg='#bfd3e1',font=('Segoe UI',10)).pack(anchor='w',pady=(3,0))
    body=ttk.Frame(app,padding=(16,10));body.pack(fill='both',expand=True)
    controls=ttk.Frame(body);controls.pack(fill='x')
    source=tk.StringVar();preset=tk.StringVar(value='Dengeli')
    state={'busy':False,'cancel':None,'result':None,'groups':[],'group':None,'images':[],'current':{},'output':None}
    messages=queue.Queue()
    entry=ttk.Entry(controls,textvariable=source);entry.pack(side='left',fill='x',expand=True)
    def choose():
        p=filedialog.askdirectory(title='FOTOGRAFLAR klasörünü seçin')
        if p:source.set(p)
    choose_btn=ttk.Button(controls,text='Fotoğraf klasörü seç',command=choose);choose_btn.pack(side='left',padx=5)
    ttk.Label(controls,text='Eşleşme').pack(side='left',padx=4)
    preset_box=ttk.Combobox(controls,textvariable=preset,values=list(PRESETS),width=9,state='readonly');preset_box.pack(side='left')
    def task(kind,worker):
        state['busy']=True;state['cancel']=threading.Event();controls_state()
        bar.configure(maximum=100,value=0)
        def work():
            try:messages.put((kind,worker(state['cancel'])))
            except InterruptedError:messages.put(('cancel',None))
            except Exception as e:messages.put(('error',str(e)))
        threading.Thread(target=work,daemon=True).start()
    def prepare_models():
        if not messagebox.askyesno('Yüz modellerini hazırla',
            'Resmi OpenCV yüz modelleri ilk kullanımda yaklaşık 39 MB indirilecektir.\n'
            'Fotoğraflarınız gönderilmez. Modeller SHA-256 ile doğrulanır. Devam edilsin mi?', parent=app):
            return
        status.set('Yüz modelleri hazırlanıyor…')
        task('models',lambda cancel:install(lambda msg:messages.put(('model_status',msg)),cancel))
    setup_btn=ttk.Button(top,text='Yüz modellerini hazırla',command=prepare_models)
    setup_btn.place(relx=1.0,rely=0.5,anchor='e',x=-10)
    def scan():
        path=source.get().strip()
        if not path:messagebox.showinfo('Yüz tanıma','Önce kaynak klasörü seçin.');return
        if not all(p.is_file() for p in paths()):
            messagebox.showinfo('Yüz tanıma','Önce Yüz modellerini hazırla düğmesine tıklayın.');return
        state['result']=None;state['groups']=[];refresh_groups()
        selected=preset.get();status.set('Yüz taraması başlıyor. İlk tarama uzun sürebilir…')
        def work(cancel):
            data=scan_faces(path,cancel=cancel,progress=lambda e:messages.put(('progress',e)))
            groups=cluster_faces(data['faces'],selected,cancel,lambda e:messages.put(('progress',e)))
            return data,groups
        task('scan',work)
    scan_btn=ttk.Button(controls,text='Yüzleri tara',style='Accent.TButton',command=scan);scan_btn.pack(side='left',padx=5)
    def regroup():
        if not state['result']:return
        rows=state['result']['faces'];selected=preset.get()
        status.set('Yerel yüz vektörlerinden gruplar yeniden oluşturuluyor…')
        task('groups',lambda cancel:cluster_faces(rows,selected,cancel,lambda e:messages.put(('progress',e))))
    regroup_btn=ttk.Button(controls,text='Grupları yenile',command=regroup);regroup_btn.pack(side='left')
    stop_btn=ttk.Button(controls,text='Durdur',command=lambda:state['cancel'].set() if state['cancel'] else None);stop_btn.pack(side='right',padx=(5,0))
    bar=ttk.Progressbar(body,mode='determinate');bar.pack(fill='x',pady=(7,3))
    status=tk.StringVar(value='Kişi grupları öneridir; kimlikleri yalnızca verdiğin isimler belirler.')
    summary=tk.StringVar(value='Henüz tarama yapılmadı.')
    ttk.Label(body,textvariable=status,wraplength=1190).pack(anchor='w',pady=(0,4))
    ttk.Label(body,textvariable=summary,font=('Segoe UI',11,'bold'),wraplength=1190).pack(anchor='w',pady=(0,6))
    actions=ttk.Frame(body);actions.pack(fill='x',pady=(0,8))
    def name_group(selected_only=False):
        group=state['group']
        if not group:return
        if selected_only:
            items=[state['current'][i] for i in member_tree.selection() if i in state['current']]
            if not items:messagebox.showinfo('Kişi adı','Önce yüz satırlarını seçin.');return
        else:items=group['faces']
        label=simpledialog.askstring('Kişi adı',f'{len(items)} yüzü hangi kişi adıyla etiketleyelim?\nAynı isimdeki gruplar birleştirilir.',initialvalue=group['label'] or '')
        if not label or not label.strip():return
        if not messagebox.askyesno('Etiket onayı',f'{len(items)} yüz "{label.strip()}" adıyla etiketlensin mi?'):return
        try:set_labels(items,label)
        except Exception as e:messagebox.showerror('Kişi adı',str(e));return
        regroup()
    name_btn=ttk.Button(actions,text='Grubu isimlendir / onayla',style='Accent.TButton',command=name_group);name_btn.pack(side='left')
    split_btn=ttk.Button(actions,text='Seçili yüzlere farklı isim ver',command=lambda:name_group(True));split_btn.pack(side='left',padx=5)
    def report():
        file=filedialog.asksaveasfilename(defaultextension='.csv',filetypes=[('CSV','*.csv')],initialfile='kisi_gruplari.csv')
        if file:
            try:export_csv(state['groups'],file)
            except Exception as e:messagebox.showerror('CSV',str(e))
    csv_btn=ttk.Button(actions,text='CSV raporu',command=report);csv_btn.pack(side='left',padx=5)
    mode=tk.StringVar(value='Sabit bağlantı')
    mode_box=ttk.Combobox(actions,textvariable=mode,values=['Sabit bağlantı','Kopyala'],width=17,state='readonly');mode_box.pack(side='right')
    ttk.Label(actions,text='Klasörleme yöntemi').pack(side='right',padx=5)
    export_row=ttk.Frame(body);export_row.pack(fill='x',pady=(0,8))
    unnamed=tk.BooleanVar(value=False);suggested=tk.BooleanVar(value=False)
    unnamed_check=ttk.Checkbutton(export_row,text='İsimsiz grupları da ekle',variable=unnamed);unnamed_check.pack(side='left')
    suggested_check=ttk.Checkbutton(export_row,text='Onaylanmamış yüz önerilerini de ekle',variable=suggested);suggested_check.pack(side='left',padx=10)
    def folder_export():
        if not state['result']:return
        if absolute(source.get())!=absolute(state['result']['root']):
            messagebox.showerror('Klasörleme','Kaynak değişti; yeniden tarayın.');return
        plan=make_export_plan(state['result'],state['groups'],unnamed.get(),suggested.get())
        if not plan['count']:
            messagebox.showinfo('Klasörleme','Önce bir kişi grubuna isim verin veya isimsiz grupları dahil edin.');return
        method='link' if mode.get()=='Sabit bağlantı' else 'copy'
        detail=('Sabit bağlantı: aynı fotoğrafa birden fazla isimle erişilir; ilave tam fotoğraf kopyası oluşturulmaz. Bir bağlantıdan yapılan düzenleme diğer bağlantılara da yansıyabilir.' if method=='link' else f'Bağımsız kopyalar oluşturulur. Yaklaşık {human(plan["logical_bytes"])} ek disk alanı gerekebilir.')
        if not messagebox.askyesno('Kişi klasörlerini oluştur',f'{len(plan["folders"])} kişi klasörü, {plan["count"]} fotoğraf girdisi oluşturulacak:\n{plan["target"]}\n\n{detail}\n\nOrijinal dosyalar yerinde kalır; mevcut dosyaların üzerine yazılmaz. Grupları gözden geçirdiysen devam et.'):
            return
        task('export',lambda cancel:export_folders(plan,method,cancel,lambda n,t:messages.put(('action_progress',(n,t))) if n%10==0 or n==t else None))
    export_btn=ttk.Button(export_row,text='Kişi klasörlerini oluştur',style='Accent.TButton',command=folder_export);export_btn.pack(side='right')
    def open_output():
        if state['output']:
            try:open_file(state['output'])
            except Exception as e:messagebox.showerror('Kişiler',str(e))
    open_btn=ttk.Button(export_row,text='Klasörleri aç',command=open_output);open_btn.pack(side='right',padx=5)
    pane=ttk.Panedwindow(body,orient='horizontal');pane.pack(fill='both',expand=True)
    left=ttk.Frame(pane,padding=(0,0,7,0));right=ttk.Frame(pane,padding=(7,0,0,0));pane.add(left,weight=1);pane.add(right,weight=4)
    ttk.Label(left,text='Kişi grupları',font=('Segoe UI',11,'bold')).pack(anchor='w')
    search=tk.StringVar();ttk.Entry(left,textvariable=search).pack(fill='x',pady=5)
    group_tree=ttk.Treeview(left,columns=('name','photos','confirmed'),show='headings',selectmode='browse')
    for c,t,w in [('name','Kişi',155),('photos','Fotoğraf',68),('confirmed','Onaylı yüz',78)]:group_tree.heading(c,text=t);group_tree.column(c,width=w,stretch=c=='name')
    group_tree.tag_configure('named',background='#dff2e8')
    y=ttk.Scrollbar(left,orient='vertical',command=group_tree.yview);group_tree.configure(yscrollcommand=y.set);y.pack(side='right',fill='y');group_tree.pack(fill='both',expand=True)
    preview_frame=ttk.Frame(right);preview_frame.pack(fill='x')
    left_preview=tk.Label(preview_frame,text='Yüz',bg='#e2e9ef',fg='#63758a',width=26,height=11)
    left_preview.pack(side='left',padx=(0,7),pady=3)
    right_preview=tk.Label(preview_frame,text='Fotoğraf',bg='#e2e9ef',fg='#63758a',width=50,height=11)
    right_preview.pack(side='left',fill='x',expand=True,pady=3)
    details=tk.StringVar(value='Bir kişi grubu seçin.')
    ttk.Label(right,textvariable=details,wraplength=900).pack(fill='x',pady=5)
    table=ttk.Frame(right);table.pack(fill='both',expand=True)
    member_tree=ttk.Treeview(table,columns=('name','tag','confidence','path'),show='headings',selectmode='extended')
    for c,t,w in [('name','Dosya',200),('tag','Elle onaylanan ad',145),('confidence','Yüz bulma',88),('path','Klasör',410)]:
        member_tree.heading(c,text=t);member_tree.column(c,width=w,stretch=c=='path')
    my=ttk.Scrollbar(table,orient='vertical',command=member_tree.yview);mx=ttk.Scrollbar(table,orient='horizontal',command=member_tree.xview);member_tree.configure(yscrollcommand=my.set,xscrollcommand=mx.set)
    my.pack(side='right',fill='y');mx.pack(side='bottom',fill='x');member_tree.pack(fill='both',expand=True)
    ttk.Label(body,text='Benzeyen kişiler ve farklı yaşlardaki yüzler yanlış gruplanabilir. Yüz eşleşmeleri yalnızca öneridir. İsim vermek, kişiyi elle doğrulamak anlamına gelir.',wraplength=1180).pack(anchor='w',pady=(7,0))
    group_map={}
    def preview(*args):
        selection=member_tree.selection();row=state['current'].get(selection[0]) if selection else None
        state['images']=[]
        if not row:
            left_preview.configure(image='',text='Yüz',width=26,height=11);right_preview.configure(image='',text='Fotoğraf',width=50,height=11);return
        details.set(f'{row["path"]} | '+(f'Onaylanan ad: {row["label"]}' if row.get('label') else 'Henüz onaylanmadı'))
        try:
            with Image.open(row['path']) as im:
                try:im.draft('RGB',(900,900))
                except Exception:pass
                im=ImageOps.exif_transpose(im).convert('RGB');im.thumbnail((850,850))
                w,h=im.size;x0,y0,x1,y1=row['box'];a,b,c,d=int(x0*w),int(y0*h),int(x1*w),int(y1*h)
                padx=int((c-a)*.2);pady=int((d-b)*.2)
                crop=im.crop((max(0,a-padx),max(0,b-pady),min(w,c+padx),min(h,d+pady)))
                crop.thumbnail((180,190));faceimg=ImageTk.PhotoImage(crop)
                draw=ImageDraw.Draw(im);draw.rectangle((a,b,c,d),outline='#ffcf25',width=max(2,w//200))
                im.thumbnail((550,225));photoimg=ImageTk.PhotoImage(im)
            state['images']=[faceimg,photoimg]
            left_preview.configure(image=faceimg,text='',width=180,height=205);right_preview.configure(image=photoimg,text='',width=550,height=225)
        except Exception:
            left_preview.configure(image='',text='Önizleme yok',width=26,height=11);right_preview.configure(image='',text='Önizleme yok',width=50,height=11)
    def show_group(*args):
        selection=group_tree.selection();g=group_map.get(selection[0]) if selection else None
        state['group']=g;state['current'].clear();member_tree.delete(*member_tree.get_children())
        if g:
            details.set(f'{g["label"] or ("Kişi "+g["id"])} • {len(g["photos"])} fotoğraf • {g["confirmed"]} onaylı yüz')
            for face in g['faces']:
                p=Path(face['path'])
                item=member_tree.insert('','end',values=(p.name,face.get('label') or '—',f'{face["score"]:.2f}',str(p.parent)))
                state['current'][item]=face
            children=member_tree.get_children()
            if children:member_tree.selection_set(children[0])
        preview();controls_state()
    def refresh_groups(*args):
        group_tree.delete(*group_tree.get_children());group_map.clear()
        term=search.get().strip().casefold()
        for g in state['groups']:
            title=g['label'] or f'Kişi {g["id"]}'
            if term and term not in title.casefold():continue
            i=group_tree.insert('','end',values=(title,len(g['photos']),g['confirmed']),tags=('named',) if g['label'] else ())
            group_map[i]=g
        children=group_tree.get_children()
        if children:group_tree.selection_set(children[0])
        show_group()
    def controls_state():
        busy=state['busy'];ready=bool(state['result'])
        for w in (entry,choose_btn,scan_btn,setup_btn,unnamed_check,suggested_check):w.configure(state='disabled' if busy else 'normal')
        for w in (preset_box,mode_box):w.configure(state='disabled' if busy else 'readonly')
        for w in (regroup_btn,csv_btn,export_btn):w.configure(state='normal' if ready and not busy else 'disabled')
        for w in (name_btn,split_btn):w.configure(state='normal' if ready and state['group'] and not busy else 'disabled')
        stop_btn.configure(state='normal' if busy else 'disabled')
        open_btn.configure(state='normal' if state['output'] and not busy else 'disabled')
    def set_summary():
        r=state['result']
        if r:
            summary.set(f'{r["photos"]:,} fotoğraf • {len(r["faces"]):,} yüz • {len(state["groups"]):,} önerilen kişi grubu • {sum(bool(g["label"]) for g in state["groups"]):,} isimli grup • {r["cache_hits"]:,} önbellek • {len(r["errors"]):,} okuma hatası')
    group_tree.bind('<<TreeviewSelect>>',show_group);member_tree.bind('<<TreeviewSelect>>',preview)
    def open_selected(event=None):
        selection=member_tree.selection();row=state['current'].get(selection[0]) if selection else None
        if row:
            try:open_file(row['path'])
            except Exception as e:messagebox.showerror('Fotoğraf',str(e))
    member_tree.bind('<Double-1>',open_selected)
    pending=[None]
    def search_delay(*args):
        if pending[0]:app.after_cancel(pending[0])
        pending[0]=app.after(240,refresh_groups)
    search.trace_add('write',search_delay)
    def poll():
        while True:
            try:kind,data=messages.get_nowait()
            except queue.Empty:break
            if kind=='model_status':status.set(data)
            elif kind=='progress':
                if data['stage']=='Yüz analizi':status.set(f'{data["photos"]:,} fotoğraf • {data["faces"]:,} yüz • {data["cached"]:,} önbellek • {data["errors"]:,} hata')
                else:
                    bar.configure(maximum=max(1,data.get('total',1)),value=data.get('done',0));status.set(f'Kişi grupları: {data.get("done",0):,} / {data.get("total",0):,}')
            elif kind=='action_progress':
                n,t=data;bar.configure(maximum=max(1,t),value=n);status.set(f'Klasörleme: {n:,}/{t:,}')
            else:
                state['busy']=False;state['cancel']=None;bar.configure(maximum=100,value=0 if kind in ('cancel','error') else 100)
                if kind=='scan':
                    state['result'],state['groups']=data;set_summary();refresh_groups()
                    status.set('Tarama tamamlandı. Grupları inceleyip isim verin veya isimsiz grupların klasörlenmesini seçin.')
                elif kind=='groups':
                    state['groups']=data;set_summary();refresh_groups();status.set('Kişi grupları güncellendi.')
                elif kind=='export':
                    state['output']=data['folder'];status.set(f'{data["created"]:,} yeni fotoğraf girdisi • {data["skipped"]:,} zaten mevcut • {len(data["failed"]):,} hata')
                    messagebox.showinfo('Kişi klasörleri',status.get()+'\n'+data['folder']+'\n'+'\n'.join(f'{x["path"]}: {x["error"]}' for x in data['failed'][:5]))
                elif kind=='models':
                    status.set('Yüz modelleri hazır. Yüzleri tara düğmesiyle başlayabilirsiniz.')
                elif kind=='cancel':status.set('İşlem durduruldu.')
                else:status.set('İşlem tamamlanamadı.');messagebox.showerror('Yüz tanıma',data)
                controls_state()
        app.after(120,poll)
    def close():
        if state['busy']:
            if messagebox.askyesno('Durdur','İşlemi durdurmak istiyor musunuz?'):state['cancel'].set()
            return
        app.destroy()
    controls_state();app.protocol('WM_DELETE_WINDOW',close);app.after(120,poll);app.mainloop()
if __name__=='__main__':launch()
