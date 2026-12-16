# -*- coding: utf-8 -*-
"""Local photo similarity review. No automatic deletion of similar photographs."""
import csv
import datetime as dt
import hashlib
import json
import math
import os
import queue
import re
import re
import sqlite3
import statistics
import threading
import time
import uuid
from collections import defaultdict
from pathlib import Path

from SmartMediaOrganizer import (media_kind,is_link_or_junction,human,open_file,clean_csv,
    QUARANTINE_DIR,VIDEO_QUARANTINE_DIR,PHOTO_QUARANTINE_DIR,FACE_OUTPUT_DIR,DATA_DIR)
from Duzlestir import absolute,within,move_no_overwrite
from VideoKopya import signature,valid_file,sample_digest,full_digest,check_cancel
try:
    from PIL import Image,ImageOps,ImageFilter,ImageStat,ImageTk
except ImportError:
    Image=ImageOps=ImageFilter=ImageStat=ImageTk=None
try:
    import numpy as np
except ImportError:
    np=None

QDIR=PHOTO_QUARANTINE_DIR
FORMAT='SMO_PHOTO_REVIEW_1'
FEATURE_VERSION=2
CACHE_PATH=DATA_DIR/'photo_features.sqlite3'
PRESETS={'Sıkı':(4,6,25,math.log(1.15)), 'Dengeli':(8,12,42,math.log(1.30)), 'Geniş':(12,18,60,math.log(1.45)), 'Seri/Sahne':(12,18,60,math.log(1.45))}
_DCT=[[math.cos(math.pi*(i+.5)*k/32)*(math.sqrt(1/32) if k==0 else math.sqrt(2/32)) for i in range(32)] for k in range(8)]
_DCT_NP=np.array(_DCT) if np is not None else None

def db_connect(path):
    path=Path(path); path.parent.mkdir(parents=True,exist_ok=True)
    db=sqlite3.connect(path,timeout=30)
    db.execute('PRAGMA journal_mode=WAL')
    db.execute("""CREATE TABLE IF NOT EXISTS features(
        path TEXT PRIMARY KEY, sig TEXT NOT NULL, version INTEGER NOT NULL,
        feature TEXT, sha TEXT)""")
    return db

DOC_NAMES=re.compile(r'(?:^|[ _.-])(?:belge|document|scan|scanned|fatura|dekont|makbuz|receipt|invoice|bilet|kimlik|dosya_tarama|taranmis)(?:$|[ _.-]|[0-9])',re.I)

def document_reason(path,rgb=None):
    """Conservative document candidates; not an identity or deletion decision."""
    stem=Path(path).stem.casefold().replace('ı','i').replace('ş','s')
    if DOC_NAMES.search(stem):return 'Belge / tarama ile ilişkili dosya adı'
    if rgb is None:return ''
    pic=rgb.copy();pic.thumbnail((320,320))
    if min(pic.size)<65:return ''
    if np is not None:
        a=np.asarray(pic,dtype=np.int16)
        gray=np.mean(a,axis=2)
        neutral=(a.max(axis=2)-a.min(axis=2))<32
        light=float(np.mean(neutral&(gray>170)))
        dark=gray<min(180,float(np.percentile(gray,87))-38)
        dark_ratio=float(np.mean(dark))
        transitions=np.sum(dark[:,1:]!=dark[:,:-1],axis=1)
        row_density=np.mean(dark,axis=1)
        text_rows=float(np.mean((transitions>=max(7,pic.width//30))&(row_density>.015)&(row_density<.50)))
        active=(transitions>=max(7,pic.width//30))&(row_density>.015)&(row_density<.50)
        bands=int(np.sum(active[1:]&~active[:-1]))
    else:
        data=list(pic.getdata());w,h=pic.size
        gs=[sum(px)/3 for px in data];light=sum(max(px)-min(px)<32 and gs[i]>170 for i,px in enumerate(data))/len(data)
        threshold=min(180,sorted(gs)[int(len(gs)*.87)]-38);dark=[v<threshold for v in gs]
        dark_ratio=sum(dark)/len(dark);active=[]
        for y in range(h):
            row=dark[y*w:(y+1)*w];density=sum(row)/w
            active.append(sum(a!=b for a,b in zip(row,row[1:]))>=max(7,w//30) and .015<density<.50)
        text_rows=sum(active)/h;bands=sum(a and not b for a,b in zip(active[1:],active[:-1]))
    if light>=.43 and .018<=dark_ratio<=.43 and text_rows>=.12 and bands>=3:
        return 'Açık renkli sayfa + çok sayıda yazı benzeri satır'
    if light>=.66 and .012<=dark_ratio<=.30 and text_rows>=.075 and bands>=3:
        return 'Tarama / fiş benzeri nötr zemin ve yazı düzeni'
    return ''

def capture_time(source):
    try:
        exif=source.getexif()
        try:v=exif.get_ifd(34665).get(36867)
        except Exception:v=None
        v=v or exif.get(36867) or exif.get(306)
        if v:return dt.datetime.strptime(str(v)[:19],'%Y:%m:%d %H:%M:%S').timestamp()
    except Exception:pass
    return None

def scene_features(rgb):
    resample=getattr(Image,'Resampling',Image).LANCZOS
    hsv=rgb.resize((48,48),resample).convert('HSV')
    hist=[0]*128
    for h,s,v in hsv.getdata():hist[(h//32)*16+(s//64)*4+v//64]+=1
    # Compact normalized-color layout, including a center crop to tolerate framing changes.
    w,h=rgb.size;crop=rgb.crop((int(w*.10),int(h*.10),max(int(w*.9),1),max(int(h*.9),1)))
    grids=[]
    for im in (rgb,crop):
        grids.append([c for px in im.resize((12,12),resample).getdata() for c in px])
    return {'hist':hist,'grids':grids}

def sequence_key(path):
    p=Path(path);stem=p.stem
    m=re.match(r'^(.*?)(?:[ ._-]*\((\d+)\)|[ ._-]*(\d+))$',stem)
    if not m:return None
    prefix=m.group(1).strip(' ._-').casefold() or 'numeric'
    return (str(p.parent).casefold(),prefix),int(m.group(2) or m.group(3))

def scene_match(a,b,near=False):
    if not a or not b or 'scene' not in a or 'scene' not in b:return False
    aa,bb=a['scene'],b['scene']
    hist=sum(min(x,y) for x,y in zip(aa['hist'],bb['hist']))/2304
    if hist<.62:return False
    ratio_a=max(a['width'],a['height'])/max(1,min(a['width'],a['height']))
    ratio_b=max(b['width'],b['height'])/max(1,min(b['width'],b['height']))
    if abs(math.log(ratio_a/ratio_b))>.50:return False
    best=1.0
    if np is not None:
        A=np.asarray(aa['grids'],dtype=np.int16).reshape(2,12,12,3)
        B=np.asarray(bb['grids'],dtype=np.int16).reshape(2,12,12,3)
        for rot in range(4):
            rotated=np.rot90(B,rot,axes=(1,2))
            best=min(best,float(np.min(np.abs(A[:,None]-rotated[None,:]).mean(axis=(2,3,4))))/255)
    else:
        def rotate(grid):
            return [grid[(11-x)*36+y*3+c] for y in range(12) for x in range(12) for c in range(3)]
        for g in bb['grids']:
            for _ in range(4):
                for p in aa['grids']:best=min(best,sum(abs(x-y) for x,y in zip(p,g))/(432*255))
                g=rotate(g)
    # The broadest rule is allowed only for very near sequence/time neighbors.
    return (hist>=.70 and best<=.19) or (hist>=.79 and best<=.27) or (near and hist>=.88 and best<=.34)

def add_scene_edges(supported,uf,cancel,progress):
    sequences=defaultdict(list);times=[]
    for i,row in enumerate(supported):
        check_cancel(cancel)
        sk=sequence_key(row['path'])
        if sk:sequences[sk[0]].append((sk[1],i))
        t=row['feature'].get('capture_time')
        if t is not None:times.append((t,i))
    pairs={}
    def identify(items,window,near_window):
        items.sort()
        for j,(value,i) in enumerate(items):
            for other,k in items[j+1:j+15]:
                gap=other-value
                if gap>window:break
                key=tuple(sorted((i,k)))
                pairs[key]=pairs.get(key,False) or gap<=near_window
    for items in sequences.values():identify(items,10,2)
    identify(times,100,8)
    for i,((a,b),near) in enumerate(pairs.items()):
        check_cancel(cancel)
        if scene_match(supported[a]['feature'],supported[b]['feature'],near):uf.union(a,b)
        if i%100==0 or i==len(pairs)-1:progress({'stage':'Seri ve sahne karşılaştırması','done':i+1,'total':len(pairs)})

def pil_features(path):
    if Image is None: raise RuntimeError('Pillow gerekli.')
    with Image.open(path) as source:
        w,h=source.size
        captured=capture_time(source)
        # Record original dimensions before JPEG draft decoding.
        try: orientation=source.getexif().get(274,1)
        except Exception: orientation=1
        if orientation in (5,6,7,8): w,h=h,w
        try: source.draft('RGB',(512,512))
        except Exception: pass
        image=ImageOps.exif_transpose(source)
        image.thumbnail((512,512))
        rgb=image.convert('RGB')
        gray=rgb.convert('L')
        resample=getattr(Image,'Resampling',Image).LANCZOS
        small=gray.resize((32,32),resample)
        if np is not None:
            arr=np.asarray(small,dtype=float)
            values=(_DCT_NP@arr@_DCT_NP.T).reshape(-1).tolist()[1:]
        else:
            pixels=list(small.getdata())
            temp=[[sum(_DCT[k][x]*pixels[y*32+x] for x in range(32)) for k in range(8)] for y in range(32)]
            values=[sum(_DCT[k][y]*temp[y][l] for y in range(32)) for k in range(8) for l in range(8)][1:]
        median=statistics.median(values)
        ph=0
        for v in values: ph=(ph<<1)|int(v>median)
        d=list(gray.resize((9,8),resample).getdata()); dh=0
        for y in range(8):
            for x in range(8): dh=(dh<<1)|int(d[y*9+x]>d[y*9+x+1])
        norm=gray.copy(); norm.thumbnail((256,256),resample)
        edge=norm.filter(ImageFilter.FIND_EDGES)
        if edge.width>2 and edge.height>2: edge=edge.crop((1,1,edge.width-1,edge.height-1))
        sharp=float(ImageStat.Stat(edge).var[0])
        color=[round(x) for x in ImageStat.Stat(rgb.resize((16,16),resample)).mean]
        return {'ph':f'{ph:016x}','dh':f'{dh:016x}','width':w,'height':h,
                'sharpness':round(sharp,2),'color':color,
                'score':.70*math.log1p(w*h)+.30*math.log1p(sharp),
                'scene':scene_features(rgb),'capture_time':captured,'document_reason':document_reason(path,rgb)}

def rank(row):
    feature=row.get('feature')
    # Prefer supported large/sharp photos; shorter names are tie breakers.
    return (-(feature['score'] if feature else -1),len(Path(row['path']).name),row['path'].casefold())

def group_record(rows,kind):
    ordered=sorted(rows,key=rank)
    return {'kind':kind,'members':[r['path'] for r in ordered],'recommended':ordered[0]['path']}

class UnionFind:
    def __init__(self,n): self.parent=list(range(n)); self.size=[1]*n
    def find(self,x):
        while self.parent[x]!=x:
            self.parent[x]=self.parent[self.parent[x]]; x=self.parent[x]
        return x
    def union(self,a,b):
        a,b=self.find(a),self.find(b)
        if a==b:return
        if self.size[a]<self.size[b]:a,b=b,a
        self.parent[b]=a; self.size[a]+=self.size[b]

class BKTree:
    def __init__(self): self.root=None
    def add(self,h,i):
        if self.root is None: self.root=[h,[i],{}]; return
        node=self.root
        while True:
            d=(h^node[0]).bit_count()
            if d==0: node[1].append(i); return
            if d not in node[2]: node[2][d]=[h,[i],{}]; return
            node=node[2][d]
    def query(self,h,radius):
        if self.root is None:return
        nodes=[self.root]
        while nodes:
            node=nodes.pop(); d=(h^node[0]).bit_count()
            if d<=radius: yield from node[1]
            for edge,n in node[2].items():
                if d-radius<=edge<=d+radius:nodes.append(n)

def similar_groups(rows,preset='Dengeli',cancel=None,progress=lambda e:None):
    cancel=cancel or threading.Event()
    hp,hd,cd,ar=PRESETS[preset]
    supported=[r for r in rows if r.get('feature')]
    uf=UnionFind(len(supported))
    fingerprints={}
    # Collapse identical features within narrow aspect/color bins before BK search.
    for i,row in enumerate(supported):
        check_cancel(cancel); f=row['feature']
        ratio=math.log(max(1,f['width'])/max(1,f['height']))
        ph=int(f['ph'],16); dh=int(f['dh'],16)
        k=(ph,dh,tuple(v//8 for v in f['color']),round(ratio*20))
        if k in fingerprints:uf.union(i,fingerprints[k])
        else:fingerprints[k]=i
    tree=BKTree(); reps=list(fingerprints.values())
    for j,i in enumerate(reps):
        check_cancel(cancel); f=supported[i]['feature']; ph,dh=int(f['ph'],16),int(f['dh'],16)
        ratio=math.log(max(1,f['width'])/max(1,f['height']))
        for m,node in enumerate(tree.query(ph,hp)):
            if m%1024==0: check_cancel(cancel)
            g=supported[node]['feature']
            if (dh^int(g['dh'],16)).bit_count()>hd:continue
            if max(abs(a-b) for a,b in zip(f['color'],g['color']))>cd:continue
            ratio2=math.log(max(1,g['width'])/max(1,g['height']))
            if abs(ratio-ratio2)>ar:continue
            uf.union(i,node)
        tree.add(ph,i)
        if j%100==0 or j==len(reps)-1:progress({'stage':'Benzerlik grupları','done':j+1,'total':len(reps)})
    if preset=='Seri/Sahne':add_scene_edges(supported,uf,cancel,progress)
    grouped=defaultdict(list)
    for i,row in enumerate(supported):grouped[uf.find(i)].append(row)
    result=[]
    for group in grouped.values():
        if len(group)<2:continue
        hashes={r.get('sha') for r in group}
        if len(hashes)==1 and None not in hashes:continue # already exact group
        result.append(group_record(group,'Benzer'))
    return sorted(result,key=lambda g:(-len(g['members']),g['recommended'].casefold()))

def scan_photos(root,db_path=CACHE_PATH,preset='Dengeli',cancel=None,progress=lambda e:None):
    if Image is None:raise RuntimeError('Pillow kurulu değil. PILLOW_KUR.bat çalıştırın.')
    cancel=cancel or threading.Event(); root=absolute(root)
    if not root.is_dir() or is_link_or_junction(root) or any(q in root.parts for q in (QDIR,QUARANTINE_DIR,VIDEO_QUARANTINE_DIR,FACE_OUTPUT_DIR)):
        raise ValueError('Geçerli bir fotoğraf klasörü seçin.')
    rows=[]; errors=[]; decode_errors=[]; cache_hits=0; last=0.0
    db=db_connect(db_path)
    def emit(stage,**kw):
        nonlocal last
        now=time.monotonic()
        if now-last>.18 or kw.pop('force',False):
            progress({'stage':stage,**kw});last=now
    try:
        def onerror(e):errors.append({'path':str(getattr(e,'filename',root)),'error':str(e)})
        for folder,dirs,names in os.walk(root,topdown=True,followlinks=False,onerror=onerror):
            check_cancel(cancel)
            dirs[:]=[d for d in dirs if d not in (QDIR,QUARANTINE_DIR,VIDEO_QUARANTINE_DIR,FACE_OUTPUT_DIR) and not is_link_or_junction(Path(folder)/d)]
            for name in names:
                check_cancel(cancel); path=absolute(Path(folder)/name)
                if media_kind(path)!='Fotoğraf':continue
                try:
                    st=valid_file(path); sig=signature(st); sigj=json.dumps(sig)
                    cached=db.execute('SELECT feature,sha,version FROM features WHERE path=? AND sig=?',(str(path),sigj)).fetchone()
                    row={'path':str(path),'sig':sig,'feature':None,'sha':cached[1] if cached else None}
                    if cached and cached[0] and cached[2]==FEATURE_VERSION:
                        row['feature']=json.loads(cached[0]);cache_hits+=1
                    else:
                        try:
                            row['feature']=pil_features(path)
                            valid_file(path,sig)
                        except (OSError,ValueError,RuntimeError,SyntaxError,Image.DecompressionBombError) as e:
                            decode_errors.append({'path':str(path),'error':str(e)});row['feature']=None
                        db.execute('INSERT OR REPLACE INTO features VALUES(?,?,?,?,?)',(str(path),sigj,FEATURE_VERSION,json.dumps(row['feature']) if row['feature'] else None,row['sha']))
                    rows.append(row)
                    if len(rows)%250==0:db.commit()
                except (OSError,ValueError) as e:errors.append({'path':str(path),'error':str(e)})
                emit('Görsel analizi',count=len(rows),cache=cache_hits)
        db.commit()
        # Exact byte duplicates: only equal sizes, sampled first. Decode failures
        # (RAW/HEIC without decoder) can still be exact duplicates.
        sizes=defaultdict(list)
        for r in rows:
            if r['sig'][0]>0:sizes[r['sig'][0]].append(r)
        candidates=sum(len(g) for g in sizes.values() if len(g)>1)
        n=0; samples=[]
        for group in sizes.values():
            if len(group)<2:continue
            split=defaultdict(list)
            for row in group:
                check_cancel(cancel)
                try:
                    # If full SHA cached, still sample to match uncached files.
                    split[sample_digest(row,cancel)].append(row)
                except OSError as e:errors.append({'path':row['path'],'error':str(e)})
                n+=1;emit('Birebir kopya adayları',done=n,total=candidates)
            samples.extend(g for g in split.values() if len(g)>1)
        exact=[];hash_total=sum(r['sig'][0] for g in samples for r in g if not r['sha']);hash_done=0
        for group in samples:
            matches=defaultdict(list)
            for row in group:
                check_cancel(cancel); n_read=0
                def on_bytes(n):
                    nonlocal n_read
                    n_read+=n;emit('SHA-256 doğrulama',done=hash_done+n_read,total=hash_total)
                try:
                    if not row['sha']:
                        row['sha']=full_digest(row['path'],cancel,row['sig'],on_bytes)
                        hash_done+=row['sig'][0]
                        db.execute('UPDATE features SET sha=? WHERE path=? AND sig=?',(row['sha'],row['path'],json.dumps(row['sig'])))
                    else:valid_file(row['path'],row['sig'])
                    matches[row['sha']].append(row)
                except OSError as e:errors.append({'path':row['path'],'error':str(e)})
            exact.extend(group_record(g,'Birebir') for g in matches.values() if len(g)>1)
        db.commit()
        similar=similar_groups(rows,preset,cancel,progress)
        documents=[]
        for row in rows:
            reason=(row.get('feature') or {}).get('document_reason') or document_reason(row['path'])
            if reason:
                g=group_record([row],'Belge');g['reason']=reason;documents.append(g)
        documents.sort(key=lambda g:g['recommended'].casefold())
        return {'root':str(root),'rows':rows,'exact':sorted(exact,key=lambda g:(-len(g['members']),g['recommended'].casefold())),
                'similar':similar,'documents':documents,'errors':errors,'decode_errors':decode_errors,'cache_hits':cache_hits,'preset':preset,
                'total_bytes':sum(r['sig'][0] for r in rows)}
    finally:db.close()

def suggest_marks(result,mode,existing=()):
    """Suggest review marks while keeping at least one in overlapping groups."""
    if mode not in ('exact','similar'): raise ValueError('Geçersiz işaretleme türü.')
    marked=set(existing)
    groups=result[mode]
    for group in groups:
        marked.update(group['members'])
    for group in groups:
        marked.discard(group['recommended'])
    for group in result['exact']+result['similar']:
        if set(group['members'])<=marked:
            marked.discard(group['recommended'])
    return marked

def selection_plan(result,selected,document_selected=()):
    rows={r['path']:r for r in result['rows']}; selected=set(selected)
    doc_allowed={p for g in result.get('documents',[]) for p in g['members']}
    doc_selected=set(document_selected)&selected
    if not doc_selected<=doc_allowed:raise ValueError('Belge seçimi tarama ile uyuşmuyor.')
    if not selected:raise ValueError('Karantinaya alınacak fotoğraf işaretlenmedi.')
    if not selected<=set(rows):raise ValueError('Seçimler mevcut tarama ile uyuşmuyor.')
    protected=defaultdict(dict)
    for group in result['exact']+result['similar']:
        members=set(group['members']); marked=members&selected
        if not marked:continue
        remaining=members-selected
        if not remaining:
            if marked<=doc_selected:continue
            raise ValueError('Bir benzer/kopya grubunun tüm fotoğrafları işaretlenmiş. Her grupta en az bir fotoğraf bırakın.')
        keeper=min((rows[p] for p in remaining),key=rank)
        for p in marked:protected[p][keeper['path']]=keeper['sig']
    entries=[]
    for path in sorted(selected):
        if not protected[path] and path not in doc_selected:raise ValueError('Fotoğraf bir doğrulanmış / benzer grup veya onaylı belge adayı değil.')
        entries.append({'original':path,'sig':rows[path]['sig'],
                        'keepers':[{'path':p,'sig':sig} for p,sig in protected[path].items()],
                        'document_candidate':path in doc_selected,'stored':f'{len(entries):08d}'+Path(path).suffix})
    return {'format':FORMAT,'root':result['root'],'entries':entries}

def photo_allowed(path,root):
    return within(path,root) and path!=root and not within(path,root/QDIR) and media_kind(path)=='Fotoğraf'

def quarantine(plan,cancel,progress):
    root=absolute(plan['root'])
    if not root.is_dir() or is_link_or_junction(root):raise ValueError('Kaynak klasör geçersiz.')
    qroot=root/QDIR
    if os.path.lexists(qroot) and (not qroot.is_dir() or is_link_or_junction(qroot)):raise ValueError('Karantina hedefi bağlantı veya dosya.')
    qroot.mkdir(exist_ok=True)
    batch=qroot/(dt.datetime.now().strftime('%Y%m%d_%H%M%S')+'_'+uuid.uuid4().hex[:8]);batch.mkdir()
    manifest=batch/'geri_yukleme.json'
    with manifest.open('x',encoding='utf-8') as f:
        json.dump(plan,f,ensure_ascii=False,indent=2);f.flush();os.fsync(f.fileno())
    moved=0;failures=[]
    with (batch/'durum.jsonl').open('x',encoding='utf-8') as log:
        for i,item in enumerate(plan['entries']):
            if cancel.is_set():break
            try:
                src=absolute(item['original'])
                if not photo_allowed(src,root):raise ValueError('Geçersiz fotoğraf yolu.')
                st=valid_file(src,item['sig'])
                for k in item['keepers']:
                    path=absolute(k['path'])
                    if path==src or not photo_allowed(path,root):raise ValueError('Geçersiz korunacak fotoğraf.')
                    valid_file(path,k['sig'])
                if st.st_dev!=batch.stat().st_dev:raise OSError('Farklı disk; atlandı.')
                stored=batch/item['stored']
                log.write(json.dumps({'i':i,'status':'started'})+'\n');log.flush()
                move_no_overwrite(src,stored);moved+=1
                rec={'i':i,'status':'moved'}
            except (OSError,ValueError,TypeError,KeyError) as e:
                failures.append({'path':item.get('original','?'),'error':str(e)})
                rec={'i':i,'status':'failed','error':str(e)}
            log.write(json.dumps(rec,ensure_ascii=False)+'\n');log.flush();progress(i+1,len(plan['entries']))
    return {'manifest':str(manifest),'moved':moved,'failed':failures,'remaining':len(plan['entries'])-moved-len(failures)}

def restore(path,cancel,progress):
    manifest=absolute(path);batch=manifest.parent
    if manifest.name!='geri_yukleme.json' or batch.parent.name!=QDIR or is_link_or_junction(batch) or is_link_or_junction(batch.parent):raise ValueError('Fotoğraf karantina kaydını seçin.')
    plan=json.loads(manifest.read_text(encoding='utf-8'));root=absolute(plan['root'])
    if plan.get('format')!=FORMAT or batch.parent!=root/QDIR:raise ValueError('Geçersiz karantina kaydı.')
    status={}
    with (batch/'durum.jsonl').open(encoding='utf-8') as f:
        for line in f:
            try:rec=json.loads(line);status[rec['i']]=rec['status']
            except (ValueError,KeyError,TypeError):pass
    restored=0;failed=[]
    for i,item in enumerate(plan['entries']):
        if cancel.is_set():break
        try:
            if status.get(i) not in ('started','moved'):continue
            src=absolute(item['original']);name=item['stored']
            if not photo_allowed(src,root) or not re.fullmatch(r'[0-9]{8}\.[A-Za-z0-9]+',name) or media_kind(name)!='Fotoğraf':raise ValueError('Geçersiz kayıt.')
            q=batch/name
            if not q.exists():continue
            st=valid_file(q)
            if (st.st_size,st.st_mtime_ns)!=tuple(item['sig'][:2]):raise OSError('Karantina fotoğrafı değişmiş.')
            if os.path.lexists(src):raise OSError('Orijinal yol dolu; üzerine yazılmadı.')
            if not src.parent.is_dir() or is_link_or_junction(src.parent) or src.parent.stat().st_dev!=st.st_dev:raise OSError('Orijinal klasör geçersiz.')
            move_no_overwrite(q,src);restored+=1
        except (OSError,ValueError,TypeError,KeyError) as e:failed.append({'path':item.get('original','?'),'error':str(e)})
        finally:progress(i+1,len(plan['entries']))
    return {'restored':restored,'failed':failed}

def export_report(result,selected,filename):
    if Path(filename).suffix.lower()!='.csv':raise ValueError('CSV uzantısı gerekli.')
    rows={r['path']:r for r in result['rows']}
    with open(filename,'w',encoding='utf-8-sig',newline='') as f:
        w=csv.writer(f,delimiter=';');w.writerow(['Tür','Grup','Dosya','Boyut (bayt)','Genişlik','Yükseklik','Netlik (göreli)','Önerilen','İşaretli','Belge aday nedeni'])
        for type_ in ('exact','similar','documents'):
            for i,g in enumerate(result.get(type_,[]),1):
                for path in g['members']:
                    row=rows[path];feat=row.get('feature') or {}
                    w.writerow([g['kind'],i,clean_csv(path),row['sig'][0],feat.get('width',''),feat.get('height',''),feat.get('sharpness',''),path==g['recommended'] and g['kind']!='Belge',path in selected,clean_csv(g.get('reason',''))])
    return filename

def launch():
    import tkinter as tk
    from tkinter import ttk,filedialog,messagebox
    app=tk.Tk();app.title('Smart Media Organizer | Benzer fotoğraflar ve belgeler • v0.9')
    app.geometry('1340x850');app.minsize(900,650);app.configure(bg='#f2f5f8')
    if Image is None:
        messagebox.showerror('Fotoğraf analizi','Pillow kurulu değil. PILLOW_KUR.bat dosyasını çalıştırıp tekrar deneyin.');app.destroy();return
    style=ttk.Style(app);style.theme_use('clam')
    style.configure('TFrame',background='#f2f5f8')
    style.configure('TLabel',background='#f2f5f8',foreground='#25354a',font=('Segoe UI',10))
    style.configure('TButton',padding=7,font=('Segoe UI',10))
    style.configure('Accent.TButton',background='#187d85',foreground='white',font=('Segoe UI',10,'bold'))
    style.configure('Treeview',rowheight=26,font=('Segoe UI',9),background='white',fieldbackground='white')
    style.configure('Treeview.Heading',font=('Segoe UI',9,'bold'),background='#dde5ec')
    top=tk.Frame(app,bg='#142a40',padx=18,pady=13);top.pack(fill='x')
    tk.Label(top,text='BENZER FOTOĞRAFLAR',bg='#142a40',fg='white',font=('Segoe UI',19,'bold')).pack(anchor='w')
    tk.Label(top,text='pHash • dHash • seri/sahne • belge adayları | İncele ve işaretle',bg='#142a40',fg='#bfd3e1',font=('Segoe UI',10)).pack(anchor='w',pady=(3,0))
    body=ttk.Frame(app,padding=(16,10));body.pack(fill='both',expand=True)
    controls=ttk.Frame(body);controls.pack(fill='x')
    path_var=tk.StringVar();preset=tk.StringVar(value='Dengeli');view=tk.StringVar(value='Benzer fotoğraflar')
    state={'busy':False,'cancel':None,'result':None,'rows':{},'marked':set(),'doc_marked':set(),'manifest':None,'group':None,'members':{},'images':[]}
    q=queue.Queue(); widgets=[]
    entry=ttk.Entry(controls,textvariable=path_var);entry.pack(side='left',fill='x',expand=True)
    def choose():
        path=filedialog.askdirectory(title='FOTOGRAFLAR klasörünü seçin')
        if path:path_var.set(path)
    choose_btn=ttk.Button(controls,text='Fotoğraf klasörü seç',command=choose);choose_btn.pack(side='left',padx=6)
    ttk.Label(controls,text='Hassasiyet').pack(side='left',padx=(5,3))
    preset_box=ttk.Combobox(controls,textvariable=preset,values=list(PRESETS),state='readonly',width=13);preset_box.pack(side='left')
    def task(name,worker):
        state['busy']=True;state['cancel']=threading.Event();set_controls()
        bar.stop();bar.configure(mode='determinate',maximum=100,value=0)
        def work():
            try:q.put((name,worker(state['cancel'])))
            except InterruptedError:q.put(('cancel',None))
            except Exception as e:q.put(('error',str(e)))
        threading.Thread(target=work,daemon=True).start()
    def discard_marks():
        return not state['marked'] or messagebox.askyesno('İşaretler','Mevcut seçimler temizlenecek. Devam edilsin mi?')
    def start_scan():
        path=path_var.get().strip()
        if not path:messagebox.showinfo('Fotoğraf analizi','Önce fotoğraf klasörü seçin.');return
        if not discard_marks():return
        state['result']=None;state['marked'].clear();state['doc_marked'].clear();state['rows'].clear();refresh_groups()
        selected_preset=preset.get();status.set('Fotoğraflar analiz ediliyor…')
        task('scan',lambda cancel:scan_photos(path,preset=selected_preset,cancel=cancel,progress=lambda e:q.put(('progress',e))))
    scan_btn=ttk.Button(controls,text='Taramayı başlat',style='Accent.TButton',command=start_scan);scan_btn.pack(side='left',padx=6)
    def regroup():
        if not state['result'] or not discard_marks():return
        state['marked'].clear();state['doc_marked'].clear();selected_preset=preset.get();rows=state['result']['rows']
        status.set('Önbellekteki görsel özelliklerden yeni gruplar üretiliyor…')
        task('regroup',lambda cancel:(selected_preset,similar_groups(rows,selected_preset,cancel,lambda e:q.put(('progress',e)))))
    regroup_btn=ttk.Button(controls,text='Grupları yenile',command=regroup);regroup_btn.pack(side='left')
    stop_btn=ttk.Button(controls,text='Durdur',command=lambda:state['cancel'].set() if state['cancel'] else None);stop_btn.pack(side='right',padx=(6,0))
    bar=ttk.Progressbar(body,mode='determinate');bar.pack(fill='x',pady=(8,3))
    status=tk.StringVar(value='Fotoğraf klasörünü seçin. İlk analiz görüntüleri açacaktır; sonraki taramalarda önbellek kullanılır.')
    summary=tk.StringVar(value='Henüz tarama yapılmadı.')
    ttk.Label(body,textvariable=status,wraplength=1230).pack(anchor='w',pady=(0,5))
    ttk.Label(body,textvariable=summary,font=('Segoe UI',11,'bold'),wraplength=1230).pack(anchor='w',pady=(0,8))
    actions=ttk.Frame(body);actions.pack(fill='x',pady=(0,8))
    views=ttk.Combobox(actions,textvariable=view,values=['Benzer fotoğraflar','Birebir kopyalar','Belge adayları'],state='readonly',width=20);views.pack(side='left')
    def mark_exact():
        if not state['result']:return
        if not state['result']['exact']:
            messagebox.showinfo('Birebir kopyalar','Birebir aynı fotoğraf grubu bulunmadı.');return
        state['marked']=suggest_marks(state['result'],'exact',state['marked'])
        view.set('Birebir kopyalar')
        refresh_members();refresh_marks()
        status.set(f'{len(state["marked"]):,} fotoğraf işaretli. Dosyalar henüz taşınmadı.')
    exact_btn=ttk.Button(actions,text='Birebir fazlaları işaretle',command=mark_exact);exact_btn.pack(side='left',padx=5)
    def mark_similar():
        if not state['result']:return
        if not state['result']['similar']:
            messagebox.showinfo('Benzer fotoğraflar','Bu hassasiyetle benzer grup bulunmadı. Seri/Sahne hassasiyetini seçip Grupları yenile butonuna basabilirsin.');return
        count=len(state['result']['similar'])
        if not messagebox.askyesno('Benzer fotoğrafları işaretle',f'{count:,} benzer grupta önerilen fotoğraflar dışındakiler işaretlenecek. Benzer fotoğraflar birebir aynı olmayabilir; saklamak istediklerinin işaretini kaldır. Her grupta en az bir fotoğraf korunacak. Henüz taşıma veya silme yapılmaz.\n\nDevam edilsin mi?'):return
        state['marked']=suggest_marks(state['result'],'similar',state['marked'])
        view.set('Benzer fotoğraflar')
        refresh_members();refresh_marks()
        status.set(f'{len(state["marked"]):,} fotoğraf işaretli. Karantina öncesi kontrol edebilirsin.')
    similar_btn=ttk.Button(actions,text='Benzer fazlaları işaretle',style='Accent.TButton',command=mark_similar);similar_btn.pack(side='left',padx=5)
    def clear_marks():
        state['marked'].clear();state['doc_marked'].clear();refresh_members();refresh_marks()
    clear_btn=ttk.Button(actions,text='İşaretleri temizle',command=clear_marks);clear_btn.pack(side='left')
    def report():
        if not state['result']:return
        filename=filedialog.asksaveasfilename(defaultextension='.csv',filetypes=[('CSV','*.csv')],initialfile='foto_benzer_gruplar.csv')
        if filename:
            try:export_report(state['result'],state['marked'],filename)
            except Exception as e:messagebox.showerror('CSV',str(e))
    report_btn=ttk.Button(actions,text='CSV raporu',command=report);report_btn.pack(side='left',padx=5)
    move_actions=ttk.Frame(body);move_actions.pack(fill='x',pady=(0,8))
    def mark_documents():
        if not state['result']:return
        docs={p for g in state['result'].get('documents',[]) for p in g['members']}
        if not docs:
            messagebox.showinfo('Belge adayları','Belge görüntüsü adayı bulunmadı.');return
        if not messagebox.askyesno('Belge adaylarını işaretle',f'{len(docs):,} belge görüntüsü adayı işaretlenecek. Fotoğraf, fatura, kimlik ve önemli evraklar yanlışlıkla aday olabilir. Önizlemeleri kontrol et. Bu aşama taşıma veya silme yapmaz.\n\nDevam edilsin mi?'):return
        state['marked'].update(docs);state['doc_marked'].update(docs)
        view.set('Belge adayları');refresh_members();refresh_marks()
        status.set(f'{len(docs):,} belge adayı işaretli. Kaldırmak istemediklerinin işaretini kaldır.')
    doc_btn=ttk.Button(move_actions,text='Belge adaylarını işaretle',command=mark_documents);doc_btn.pack(side='left')

    def action_progress(n,total):
        if n%10==0 or n==total:q.put(('action_progress',(n,total)))
    def quarantine_action():
        if not state['result']:return
        if absolute(path_var.get())!=absolute(state['result']['root']):
            messagebox.showerror('Karantina','Klasör değişti, yeniden tarayın.');return
        try:plan=selection_plan(state['result'],state['marked'],state['doc_marked'])
        except ValueError as e:messagebox.showerror('Karantina',str(e));return
        if not messagebox.askyesno('Karantina onayı',f'{len(plan["entries"])} işaretli fotoğraf karantinaya taşınacak. Benzer fotoğraflar ve belge adayları için seçimi sizin yaptığınız kabul edilir. Önemli evrakı kontrol edin. Kalıcı silme yapılmaz. Devam edilsin mi?'):return
        task('quarantine',lambda cancel:quarantine(plan,cancel,action_progress))
    q_btn=ttk.Button(move_actions,text='İşaretlileri karantinaya al',style='Accent.TButton',command=quarantine_action);q_btn.pack(side='right')
    def restore_action():
        initial=str(Path(state['manifest']).parent) if state['manifest'] else (path_var.get() or None)
        p=filedialog.askopenfilename(title='Fotoğraf karantina geri_yukleme.json kaydını seç',initialdir=initial,initialfile='geri_yukleme.json',filetypes=[('JSON','*.json')])
        if p and messagebox.askyesno('Geri yükleme','Karantinadaki fotoğraflar orijinal yerlerine taşınsın mı? Mevcut dosyanın üzerine yazılmaz.'):
            task('restore',lambda cancel:restore(p,cancel,action_progress))
    restore_btn=ttk.Button(move_actions,text='Geri yükle',command=restore_action);restore_btn.pack(side='right',padx=5)
    def open_quarantine():
        if state['manifest']:
            try:open_file(str(Path(state['manifest']).parent))
            except Exception as e:messagebox.showerror('Karantina',str(e))
    open_btn=ttk.Button(move_actions,text='Karantinayı aç',command=open_quarantine);open_btn.pack(side='right')
    paned=ttk.Panedwindow(body,orient='horizontal');paned.pack(fill='both',expand=True)
    left=ttk.Frame(paned,padding=(0,0,8,0));right=ttk.Frame(paned,padding=(8,0,0,0));paned.add(left,weight=1);paned.add(right,weight=4)
    ttk.Label(left,text='Fotoğraf grupları',font=('Segoe UI',11,'bold')).pack(anchor='w')
    search=tk.StringVar();search_entry=ttk.Entry(left,textvariable=search);search_entry.pack(fill='x',pady=(4,5))
    groups_tree=ttk.Treeview(left,columns=('n','marked','name'),show='headings',selectmode='browse')
    groups_tree.heading('n',text='Adet');groups_tree.column('n',width=52,minwidth=42,stretch=False)
    groups_tree.heading('marked',text='İşaretli');groups_tree.column('marked',width=62,minwidth=55,stretch=False)
    groups_tree.heading('name',text='Fotoğraf / önerilen');groups_tree.column('name',width=180)
    groups_tree.tag_configure('has_marks',background='#fff0cf')
    gy=ttk.Scrollbar(left,orient='vertical',command=groups_tree.yview);groups_tree.configure(yscrollcommand=gy.set)
    gy.pack(side='right',fill='y');groups_tree.pack(fill='both',expand=True)
    comparison=ttk.Frame(right);comparison.pack(fill='x')
    previews=[]
    for heading in ('Saklama önerisi','İncelenen fotoğraf'):
        frame=tk.Frame(comparison,bg='white',padx=6,pady=6)
        frame.pack(side='left',fill='both',expand=True,padx=(0,6))
        tk.Label(frame,text=heading,font=('Segoe UI',10,'bold'),bg='white',fg='#142a40').pack(anchor='w')
        image_label=tk.Label(frame,bg='#e2e8ef',text='Fotoğraf seçin',width=42,height=10,fg='#53677b')
        image_label.pack(fill='x',pady=5)
        label=tk.Label(frame,bg='white',fg='#24354a',text='',wraplength=320,justify='left',font=('Segoe UI',9))
        label.pack(anchor='w',fill='x')
        previews.append((image_label,label))
    member_bar=ttk.Frame(right);member_bar.pack(fill='x',pady=(8,4))
    marked_label=tk.StringVar(value='0 fotoğraf işaretli')
    ttk.Label(member_bar,textvariable=marked_label,font=('Segoe UI',10,'bold')).pack(side='left')
    def toggle_selected():
        paths={state['members'][i] for i in member_tree.selection() if i in state['members']}
        if not paths:return
        if paths<=state['marked']:state['marked']-=paths
        else:
            state['marked']|=paths
            if state['group'] and state['group']['kind']=='Belge':state['doc_marked']|=paths
        refresh_members(keep_selection=True);refresh_marks(paths)
    toggle_btn=ttk.Button(member_bar,text='Seçili fotoğraf(lar)ı işaretle / kaldır',command=toggle_selected);toggle_btn.pack(side='right')
    def mark_group():
        g=state['group']
        if not g:return
        if g['kind']=='Belge':toggle_selected();return
        if g['kind']=='Benzer' and not messagebox.askyesno('Benzer grup','Bu grubun önerilen fotoğrafı dışındaki tüm fotoğrafları işaretlemek istiyor musunuz? Benzer görüntüler birebir aynı olmak zorunda değildir.'):return
        state['marked'] -= {g['recommended']}
        state['marked'] |= set(g['members'])-{g['recommended']}
        refresh_members(keep_selection=True);refresh_marks(set(g['members']))
    group_btn=ttk.Button(member_bar,text='Önerilen dışındakileri işaretle',command=mark_group);group_btn.pack(side='right',padx=5)
    member_panel=ttk.Frame(right);member_panel.pack(fill='both',expand=True)
    cols=('mark','name','res','sharp','size','role')
    member_tree=ttk.Treeview(member_panel,columns=cols,show='headings',selectmode='extended')
    for c,t,w in zip(cols,('İşaret','Dosya','Çözünürlük','Netlik','Boyut','Öneri'),(78,240,119,80,83,90)):
        member_tree.heading(c,text=t);member_tree.column(c,width=w,minwidth=48,stretch=c=='name')
    member_tree.tag_configure('marked',background='#fff0cf');member_tree.tag_configure('recommended',background='#dff2e8')
    my=ttk.Scrollbar(member_panel,orient='vertical',command=member_tree.yview);mx=ttk.Scrollbar(member_panel,orient='horizontal',command=member_tree.xview)
    member_tree.configure(yscrollcommand=my.set,xscrollcommand=mx.set)
    my.pack(side='right',fill='y');mx.pack(side='bottom',fill='x');member_tree.pack(fill='both',expand=True)
    ttk.Label(body,text='Benzer gruplar zincirleme eşleşebilir; tüm grup üyeleri birbirinin birebir aynısı değildir. Netlik/çözünürlük yalnızca saklama önerisidir. Uzantısı desteklenmeyen dosyalar görsel karşılaştırmaya katılmaz.',wraplength=1210).pack(anchor='w',pady=(7,0))
    group_map={}; path_group_items={}
    def refresh_marks(changed=None):
        state['doc_marked']&=state['marked']
        total=sum(state['rows'][p]['sig'][0] for p in state['marked'] if p in state['rows'])
        marked_label.set(f'{len(state["marked"]):,} işaretli ({len(state["doc_marked"]):,} belge) • {human(total)}')
        ids=list(group_map) if changed is None else {path_group_items[p] for p in changed if p in path_group_items}
        for i in ids:
            g=group_map.get(i)
            if not g:continue
            n=sum(p in state['marked'] for p in g['members'])
            groups_tree.item(i,values=(len(g['members']),n,Path(g['recommended']).name),tags=('has_marks',) if n else ())
        set_controls()
    def draw_preview(index,path):
        widget,label=previews[index]
        if not path or path not in state['rows']:
            widget.configure(image='',text='Fotoğraf seçin',width=42,height=10);label.configure(text='');return None
        row=state['rows'][path];feat=row.get('feature') or {}
        label.configure(text=f'{Path(path).name}\n{feat.get("width","?")} × {feat.get("height","?")}  |  Netlik {feat.get("sharpness","—")}  |  {human(row["sig"][0])}\n{path}')
        try:
            with Image.open(path) as im:
                try:im.draft('RGB',(420,300))
                except Exception:pass
                im=ImageOps.exif_transpose(im);im.thumbnail((370,210))
                thumb=ImageTk.PhotoImage(im.copy())
            widget.configure(image=thumb,text='',width=370,height=210)
            return thumb
        except Exception:
            widget.configure(image='',text='Önizleme kullanılamıyor',width=42,height=10)
            return None
    def update_previews(*args):
        g=state['group']
        if not g:state['images']=[draw_preview(0,None),draw_preview(1,None)];return
        sel=member_tree.selection()
        path=state['members'].get(sel[0]) if sel else None
        if not path:path=g['members'][1] if len(g['members'])>1 else g['recommended']
        if g['kind']=='Belge':
            state['images']=[draw_preview(0,None),draw_preview(1,path)]
            previews[0][1].configure(text='BELGE ADAYI: '+g.get('reason',''))
        else:state['images']=[draw_preview(0,g['recommended']),draw_preview(1,path)]
    def refresh_members(keep_selection=False):
        previous={state['members'].get(i) for i in member_tree.selection()} if keep_selection else set()
        member_tree.delete(*member_tree.get_children());state['members'].clear()
        g=state['group']
        if g:
            for path in g['members']:
                row=state['rows'][path];f=row.get('feature') or {}
                marks='✓ EVET' if path in state['marked'] else '—'
                role='BELGE ADAYI' if g['kind']=='Belge' else 'ÖNERİLEN' if path==g['recommended'] else ''
                tag='marked' if path in state['marked'] else 'recommended' if role=='ÖNERİLEN' else ''
                item=member_tree.insert('','end',values=(marks,Path(path).name,f'{f.get("width","?")} × {f.get("height","?")}',f.get('sharpness','—'),human(row['sig'][0]),role),tags=(tag,) if tag else ())
                state['members'][item]=path
                if path in previous:member_tree.selection_add(item)
            if not member_tree.selection() and member_tree.get_children():
                items=member_tree.get_children();member_tree.selection_set(items[1] if len(items)>1 else items[0])
        update_previews()
    def on_group(event=None):
        ids=groups_tree.selection()
        state['group']=group_map.get(ids[0]) if ids else None
        refresh_members()
    def refresh_groups(*args):
        groups_tree.delete(*groups_tree.get_children());group_map.clear();path_group_items.clear();state['group']=None
        result=state['result']
        if result:
            groups=result['similar'] if view.get()=='Benzer fotoğraflar' else result.get('documents',[]) if view.get()=='Belge adayları' else result['exact']
            term=search.get().strip().casefold()
            for g in groups:
                if term and not any(term in p.casefold() for p in g['members']):continue
                i=groups_tree.insert('','end',values=(len(g['members']),sum(p in state['marked'] for p in g['members']),Path(g['recommended']).name))
                group_map[i]=g
                for p in g['members']:path_group_items[p]=i
            children=groups_tree.get_children()
            if children:groups_tree.selection_set(children[0]);state['group']=group_map[children[0]]
        refresh_members();refresh_marks()
    def set_summary():
        r=state['result']
        if not r:summary.set('Henüz tarama yapılmadı.');return
        summary.set(f'{len(r["rows"]):,} fotoğraf • {human(r["total_bytes"])} • {len(r["exact"]):,} birebir grup • {len(r["similar"]):,} benzer grup • {len(r.get("documents",[])):,} belge adayı • Önbellek: {r["cache_hits"]:,} • Görsel analizi yok: {len(r["decode_errors"]):,} • Okuma hatası: {len(r["errors"]):,}')
    def set_controls():
        busy=state['busy'];ready=bool(state['result'])
        for w in (entry,choose_btn,scan_btn,restore_btn):w.configure(state='disabled' if busy else 'normal')
        preset_box.configure(state='disabled' if busy else 'readonly');views.configure(state='disabled' if busy else 'readonly')
        for w in (regroup_btn,exact_btn,similar_btn,doc_btn,clear_btn,report_btn,group_btn,toggle_btn):w.configure(state='normal' if ready and not busy else 'disabled')
        group_btn.configure(state='normal' if ready and state['group'] and state['group']['kind']!='Belge' and not busy else 'disabled')
        q_btn.configure(state='normal' if ready and state['marked'] and not busy else 'disabled')
        open_btn.configure(state='normal' if state['manifest'] and not busy else 'disabled')
        stop_btn.configure(state='normal' if busy else 'disabled')
    groups_tree.bind('<<TreeviewSelect>>',on_group);member_tree.bind('<<TreeviewSelect>>',update_previews)
    def mark_cell(event):
        if state['busy'] or member_tree.identify_region(event.x,event.y)!='cell' or member_tree.identify_column(event.x)!='#1':return
        item=member_tree.identify_row(event.y)
        p=state['members'].get(item)
        if p:
            if p in state['marked']:state['marked'].remove(p)
            else:
                state['marked'].add(p)
                if state['group'] and state['group']['kind']=='Belge':state['doc_marked'].add(p)
            member_tree.selection_set(item)
            refresh_members(keep_selection=True);refresh_marks({p})
            return 'break'
    member_tree.bind('<Button-1>',mark_cell)
    member_tree.bind('<Double-1>',lambda event:toggle_selected() if not state['busy'] and member_tree.identify_column(event.x)!='#1' else None)
    view.trace_add('write',refresh_groups)
    pending=[None]
    def delayed(*args):
        if pending[0]:app.after_cancel(pending[0])
        pending[0]=app.after(260,refresh_groups)
    search.trace_add('write',delayed)
    def poll():
        while True:
            try:kind,data=q.get_nowait()
            except queue.Empty:break
            if kind=='progress':
                stage=data['stage']
                if stage=='Görsel analizi':
                    status.set(f'Görsel analizi: {data["count"]:,} fotoğraf • {data["cache"]:,} önbellekten')
                else:
                    done,total=data.get('done',0),data.get('total',0)
                    bar.configure(maximum=max(1,total),value=done)
                    status.set(f'{stage}: '+(f'{human(done)} / {human(total)}' if stage=='SHA-256 doğrulama' else f'{done:,} / {total:,}'))
            elif kind=='action_progress':
                n,t=data;bar.configure(maximum=max(1,t),value=n);status.set(f'İşlem: {n:,} / {t:,}')
            else:
                state['busy']=False;state['cancel']=None
                bar.configure(maximum=100,value=0 if kind in ('error','cancel') else 100)
                if kind=='scan':
                    state['result']=data;state['rows']={r['path']:r for r in data['rows']};set_summary();refresh_groups()
                    status.set('Tarama tamamlandı. Grup seçip fotoğrafları karşılaştırın; işaretlenenler siz onaylamadan taşınmaz.')
                elif kind=='regroup':
                    state['result']['preset'],state['result']['similar']=data;set_summary();refresh_groups();status.set('Gruplar güncellendi.')
                elif kind=='quarantine':
                    state['manifest']=data['manifest'];state['result']=None;state['rows'].clear();state['marked'].clear();state['doc_marked'].clear();refresh_groups()
                    summary.set(f'{data["moved"]} fotoğraf karantinaya taşındı • {len(data["failed"])} hata • {data["remaining"]} bekleyen')
                    status.set('Karantina hazır. Arşivi yeniden tarayarak güncelleyebilirsiniz.')
                    messagebox.showinfo('Karantina',summary.get()+'\n\n'+data['manifest']+'\n'+'\n'.join(f'{x["path"]}: {x["error"]}' for x in data['failed'][:5]))
                elif kind=='restore':
                    state['result']=None;state['rows'].clear();state['marked'].clear();state['doc_marked'].clear();refresh_groups()
                    summary.set(f'{data["restored"]} geri yüklendi • {len(data["failed"])} hata');status.set('Geri yükleme tamamlandı. Yeniden tarayın.')
                    messagebox.showinfo('Geri yükle',summary.get()+'\n'+'\n'.join(f'{x["path"]}: {x["error"]}' for x in data['failed'][:5]))
                elif kind=='cancel':status.set('Analiz durduruldu.')
                else:status.set('İşlem tamamlanamadı.');messagebox.showerror('Fotoğraf analizi',data)
                set_controls()
        app.after(120,poll)
    def close():
        if state['busy']:
            if messagebox.askyesno('Durdur','İşlemi güvenli biçimde durdurmak ister misiniz?'):state['cancel'].set()
            return
        app.destroy()
    set_controls();app.protocol('WM_DELETE_WINDOW',close);app.after(120,poll);app.mainloop()

if __name__=='__main__':launch()
