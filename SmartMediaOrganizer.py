# -*- coding: utf-8 -*-
"""Smart Media Organizer — local, read-only media inventory and exact duplicates."""
import csv
import datetime as dt
import hashlib
import json
import re
import unicodedata
import uuid
import os
import queue
import sqlite3
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path

IMAGE_EXT = {'.jpg','.jpeg','.png','.webp','.heic','.heif','.bmp','.tif','.tiff','.gif','.dng','.raw','.cr2','.cr3','.nef','.arw','.orf','.raf','.rw2','.avif'}
VIDEO_EXT = {'.mp4','.mov','.avi','.mkv','.m4v','.wmv','.mts','.m2ts','.3gp','.mpg','.mpeg','.webm','.vob','.flv','.ts','.mxf'}
APP_NAME = 'Smart Media Organizer'
VERSION = '0.9'
QUARANTINE_DIR = "SmartMediaOrganizer_SS_Karantina"
VIDEO_QUARANTINE_DIR = "VIDEO_KOPYA_KARANTINA"
PHOTO_QUARANTINE_DIR = "FOTO_BENZER_KARANTINA"
FACE_OUTPUT_DIR = "SMO_KISILER"
try:
    from PIL import Image, ImageOps, ImageTk
except ImportError:
    Image = ImageOps = ImageTk = None

DATA_DIR = Path(os.environ.get('LOCALAPPDATA') or Path.home() / '.local' / 'share') / 'SmartMediaOrganizer'
DB_PATH = DATA_DIR / 'media_index.sqlite3'

SCHEMA = """
CREATE TABLE IF NOT EXISTS cache (
 path TEXT PRIMARY KEY, size INTEGER, mtime INTEGER, ctime INTEGER, sha TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS runs (
 id INTEGER PRIMARY KEY, started TEXT NOT NULL, completed INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS files (
 run_id INTEGER, path TEXT, kind TEXT, size INTEGER, mtime INTEGER, ctime INTEGER,
 media_date TEXT, date_source TEXT, sha TEXT, issue TEXT DEFAULT '',
 PRIMARY KEY(run_id,path)
);
CREATE INDEX IF NOT EXISTS ix_files_size ON files(run_id,size);
CREATE INDEX IF NOT EXISTS ix_files_sha ON files(run_id,sha);
CREATE TABLE IF NOT EXISTS errors(run_id INTEGER, path TEXT, message TEXT);
"""

class Cancelled(Exception):
    pass

class ClosingConnection(sqlite3.Connection):
    """Commit or roll back the transaction, then release the database file."""
    def __exit__(self, exc_type, exc, traceback):
        try:
            return super().__exit__(exc_type, exc, traceback)
        finally:
            self.close()

def connect(db_path=DB_PATH):
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=30, factory=ClosingConnection)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute('PRAGMA journal_mode=WAL')
        conn.executescript(SCHEMA)
        cols={row[1] for row in conn.execute('PRAGMA table_info(runs)')}
        if 'hash_done' not in cols:
            conn.execute('ALTER TABLE runs ADD COLUMN hash_done INTEGER DEFAULT 1')
        cols={row[1] for row in conn.execute('PRAGMA table_info(files)')}
        if 'screen_reason' not in cols:
            conn.execute("ALTER TABLE files ADD COLUMN screen_reason TEXT DEFAULT ''")
            conn.executemany('UPDATE files SET screen_reason=? WHERE run_id=? AND path=?',
                ((screenshot_reason(row['path'],row['kind']),row['run_id'],row['path'])
                 for row in conn.execute('SELECT run_id,path,kind FROM files').fetchall()))
        conn.commit()
        return conn
    except BaseException:
        conn.close()
        raise

def human(n):
    for unit in ('B','KB','MB','GB','TB','PB'):
        if n < 1000 or unit == 'PB':
            return f'{n:.0f} {unit}' if unit == 'B' else f'{n:.2f} {unit}'
        n /= 1000

def normalized(path):
    return os.path.normcase(os.path.abspath(os.fspath(path)))

def media_kind(path):
    ext = Path(path).suffix.lower()
    if ext in IMAGE_EXT: return 'Fotoğraf'
    if ext in VIDEO_EXT: return 'Video'
    return None

def normalize_text(value):
    value=unicodedata.normalize('NFKD',value.casefold().replace('ı','i'))
    return ''.join(c for c in value if not unicodedata.combining(c))

def screenshot_reason(path,kind):
    if kind!='Fotoğraf': return ''
    folder_names={'screenshots','screenshot','screen shots','screen shot','screen captures','screencaptures','ekran goruntuleri','ekran goruntusu','smartselect','smart select','screen capture'}
    p=Path(path)
    for folder in p.parts[:-1]:
        if normalize_text(folder).replace('_',' ').strip() in folder_names:
            return 'Ekran görüntüsü klasörü'
    name=normalize_text(p.stem)
    test=r'^(?:screen[ _-]?(?:shot|capture)(?:s)?|ekran[ _-]?goruntusu|smart[ _-]?select|snipaste|snipping[ _-]?tool)(?=$|[\s_\-.(0-9])'
    if re.match(test,name):
        return 'Ekran görüntüsü dosya adı'
    if re.match(r'^ss[_ -]?20[0-9]{6}(?:$|[_ -])',name):
        return 'SS + tarih dosya adı'
    return ''

def local_date(st):
    try: return dt.datetime.fromtimestamp(st.st_mtime).strftime('%Y-%m-%d %H:%M:%S')
    except (OverflowError, OSError, ValueError): return ''

def media_date(path, kind, st, use_metadata):
    if use_metadata and kind == 'Fotoğraf' and Image:
        try:
            with Image.open(path) as image:
                exif = image.getexif()
                values = []
                try:
                    e = exif.get_ifd(34665)
                    values.extend([(e.get(36867), 'EXIF çekim tarihi'), (e.get(36868), 'EXIF sayısallaştırma tarihi')])
                except Exception:
                    pass
                values.extend([(exif.get(36867), 'EXIF çekim tarihi'), (exif.get(36868), 'EXIF sayısallaştırma tarihi'), (exif.get(306), 'EXIF değişiklik tarihi')])
                for value, source in values:
                    if value:
                        try: return dt.datetime.strptime(str(value).strip().strip('\x00'), '%Y:%m:%d %H:%M:%S').isoformat(sep=' '), source
                        except ValueError: pass
        except Exception:
            pass
    # Intentionally use mtime only as a clearly labeled fallback, not creation date.
    return local_date(st), 'Dosya değişiklik tarihi (tahmini)'

def is_link_or_junction(path):
    if os.path.islink(path):
        return True
    fn = getattr(os.path, 'isjunction', None)
    if fn and fn(path):
        return True
    if os.name == 'nt':
        try:
            return bool(os.lstat(path).st_file_attributes & getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0x400))
        except OSError:
            return False
    return False

def check_cancel(event):
    if event.is_set(): raise Cancelled()

def file_hash(path, expected, event, on_bytes):
    h = hashlib.sha256()
    before = os.stat(path, follow_symlinks=False)
    sig = (before.st_size, before.st_mtime_ns, before.st_ctime_ns)
    if sig != expected or not stat.S_ISREG(before.st_mode) or is_link_or_junction(path):
        raise OSError('Dosya taramadan sonra değişti veya bağlantı oldu.')
    with open(path, 'rb') as handle:
        while True:
            check_cancel(event)
            chunk = handle.read(4 * 1024 * 1024)
            if not chunk: break
            h.update(chunk)
            on_bytes(len(chunk))
    after = os.stat(path, follow_symlinks=False)
    if (after.st_size, after.st_mtime_ns, after.st_ctime_ns) != expected:
        raise OSError('Dosya okunurken değişti.')
    return h.hexdigest()

def latest_run(conn):
    return conn.execute('SELECT max(id) FROM runs WHERE completed=1').fetchone()[0]

def scan(roots, db_path=DB_PATH, cancel=None, progress=None, use_metadata=False, rehash=False, do_hash=False):
    cancel = cancel or threading.Event()
    progress = progress or (lambda event: None)
    conn = connect(db_path)
    run_id = None
    try:
        cur = conn.execute('INSERT INTO runs(started,hash_done) VALUES(?,?)', (dt.datetime.now().isoformat(timespec='seconds'),int(do_hash)))
        run_id = cur.lastrowid
        conn.commit()
        visited = set()
        count = total = errors = 0
        last = 0.0
        def log_error(path, exc):
            nonlocal errors
            errors += 1
            conn.execute('INSERT INTO errors VALUES(?,?,?)', (run_id, str(path), str(exc)))
        def emit(stage, **extra):
            nonlocal last
            now = time.monotonic()
            if now - last >= .18 or extra.get('force'):
                progress(dict(stage=stage, count=count, total=total, errors=errors, **extra))
                last = now
        for root in roots:
            check_cancel(cancel)
            if not os.path.isdir(root):
                log_error(root, 'Klasör bulunamadı veya erişilemiyor.')
                continue
            if is_link_or_junction(root) or QUARANTINE_DIR in Path(root).parts or VIDEO_QUARANTINE_DIR in Path(root).parts or PHOTO_QUARANTINE_DIR in Path(root).parts or FACE_OUTPUT_DIR in Path(root).parts:
                log_error(root, 'Bağlantı, junction veya karantina klasörü atlandı.')
                continue
            for folder, dirs, names in os.walk(root, topdown=True, followlinks=False, onerror=lambda exc: log_error(getattr(exc, 'filename', root), exc)):
                check_cancel(cancel)
                key = normalized(folder)
                if key in visited:
                    dirs[:] = []
                    continue
                visited.add(key)
                dirs[:] = [d for d in dirs if d not in (QUARANTINE_DIR, VIDEO_QUARANTINE_DIR, PHOTO_QUARANTINE_DIR, FACE_OUTPUT_DIR) and not is_link_or_junction(os.path.join(folder, d))]
                for name in names:
                    check_cancel(cancel)
                    path = os.path.abspath(os.path.join(folder, name))
                    kind = media_kind(path)
                    if not kind: continue
                    try:
                        st = os.stat(path, follow_symlinks=False)
                        if not stat.S_ISREG(st.st_mode) or (os.name=='nt' and getattr(st,'st_file_attributes',0) & 0x400): continue
                        date, source = media_date(path, kind, st, use_metadata)
                        cur = conn.execute('INSERT OR IGNORE INTO files(run_id,path,kind,size,mtime,ctime,media_date,date_source,screen_reason) VALUES(?,?,?,?,?,?,?,?,?)',
                            (run_id,path,kind,st.st_size,st.st_mtime_ns,st.st_ctime_ns,date,source,screenshot_reason(path,kind)))
                        if cur.rowcount:
                            count += 1
                            total += st.st_size
                        if cur.rowcount and count % 500 == 0: conn.commit()
                        emit('Envanter', current=path)
                    except OSError as exc:
                        log_error(path, exc)
        conn.commit()
        check_cancel(cancel)
        # Size is a necessary condition for exact byte matches. Do not hash unique sizes.
        candidates = conn.execute("""
        SELECT path,size,mtime,ctime FROM files WHERE run_id=? AND size IN
        (SELECT size FROM files WHERE run_id=? GROUP BY size HAVING count(*)>1)
        ORDER BY size,path
        """, (run_id,run_id)).fetchall() if do_hash else []
        candidate_total = sum(row['size'] for row in candidates)
        done = read = 0
        cached = 0
        def on_bytes(n):
            nonlocal read
            read += n
            emit('SHA-256', done_bytes=done+read, hash_bytes=candidate_total, current=current, checked=i, candidates=len(candidates), cached=cached)
        for i,row in enumerate(candidates):
            check_cancel(cancel)
            current = row['path']
            size, mtime, ctime = row['size'],row['mtime'],row['ctime']
            read = 0
            try:
                latest = os.stat(current, follow_symlinks=False)
                if (latest.st_size,latest.st_mtime_ns,latest.st_ctime_ns) != (size,mtime,ctime) or is_link_or_junction(current):
                    raise OSError('Dosya taramadan sonra değişti.')
                old = None if rehash else conn.execute('SELECT sha FROM cache WHERE path=? AND size=? AND mtime=? AND ctime=?',(current,size,mtime,ctime)).fetchone()
                if old:
                    sha = old['sha']
                    cached += 1
                else:
                    sha = file_hash(current,(size,mtime,ctime),cancel,on_bytes)
                    conn.execute('INSERT OR REPLACE INTO cache VALUES(?,?,?,?,?)',(current,size,mtime,ctime,sha))
                conn.execute('UPDATE files SET sha=? WHERE run_id=? AND path=?',(sha,run_id,current))
            except OSError as exc:
                conn.execute('UPDATE files SET issue=? WHERE run_id=? AND path=?',(str(exc),run_id,current))
                log_error(current,exc)
            done += size
            if i % 100 == 0: conn.commit()
            emit('SHA-256', done_bytes=done, hash_bytes=candidate_total, current=current, checked=i+1, candidates=len(candidates), cached=cached)
        check_cancel(cancel)
        conn.execute('UPDATE runs SET completed=1 WHERE id=?',(run_id,))
        # Keep the previous completed inventory until the new scan succeeds.
        conn.execute('DELETE FROM files WHERE run_id<>?',(run_id,))
        conn.execute('DELETE FROM errors WHERE run_id<>?',(run_id,))
        conn.execute('DELETE FROM runs WHERE id<>?',(run_id,))
        conn.commit()
        emit('Tamamlandı', force=True, current='', checked=len(candidates), candidates=len(candidates), cached=cached)
        return run_id
    except BaseException:
        if run_id is not None:
            conn.rollback()
            conn.execute('DELETE FROM files WHERE run_id=?',(run_id,))
            conn.execute('DELETE FROM errors WHERE run_id=?',(run_id,))
            conn.execute('DELETE FROM runs WHERE id=?',(run_id,))
            conn.commit()
        raise
    finally:
        conn.close()

def stats(conn, run_id):
    result = conn.execute('SELECT count(*) n,coalesce(sum(size),0) total,coalesce(sum(kind="Fotoğraf"),0) images,coalesce(sum(kind="Video"),0) videos FROM files WHERE run_id=?',(run_id,)).fetchone()
    dup = conn.execute('SELECT count(*) groups,coalesce(sum(n),0) members,coalesce(sum(n-1),0) extra,coalesce(sum((n-1)*size),0) potential FROM (SELECT count(*) n,max(size) size FROM files WHERE run_id=? AND sha IS NOT NULL GROUP BY sha,size HAVING count(*)>1)',(run_id,)).fetchone()
    errs=conn.execute('SELECT count(*) FROM errors WHERE run_id=?',(run_id,)).fetchone()[0]
    screens=conn.execute("SELECT count(*) FROM files WHERE run_id=? AND screen_reason<>''",(run_id,)).fetchone()[0]
    hash_done=conn.execute("SELECT hash_done FROM runs WHERE id=?",(run_id,)).fetchone()
    return dict(result)|dict(dup)|{'errors':errs,'screens':screens,'hash_done':bool(hash_done and hash_done[0])}

def get_rows(conn,run_id,mode='all',search='',limit=2000):
    sql = 'SELECT * FROM files WHERE run_id=?'
    args=[run_id]
    if mode=='dups':
        sql += ' AND sha IS NOT NULL AND (sha,size) IN (SELECT sha,size FROM files WHERE run_id=? AND sha IS NOT NULL GROUP BY sha,size HAVING count(*)>1)'
        args.append(run_id)
    elif mode=='images': sql += " AND kind='Fotoğraf'"
    elif mode=='videos': sql += " AND kind='Video'"
    elif mode=='screens': sql += " AND screen_reason<>''"
    if search.strip():
        sql += " AND instr(lower(path),lower(?))>0"
        args.append(search.strip())
    sql += ' ORDER BY '+('sha,size,path' if mode=='dups' else 'media_date DESC,path')
    if limit is not None:
        sql+=' LIMIT ?'; args.append(limit)
    return conn.execute(sql,args)

def clean_csv(value):
    if isinstance(value,str) and value.startswith(('=','+','-','@','\t','\r')):
        return "'"+value
    return value

def export_csv(conn,run_id,filename,mode):
    if Path(filename).suffix.lower() != '.csv':
        raise ValueError('Rapor dosyası .csv uzantılı olmalıdır.')
    with open(filename,'w',encoding='utf-8-sig',newline='') as f:
        writer=csv.writer(f,delimiter=';')
        if mode=='errors':
            writer.writerow(['Dosya / klasör','Hata'])
            for row in conn.execute('SELECT path,message FROM errors WHERE run_id=? ORDER BY path',(run_id,)):
                writer.writerow([clean_csv(x) for x in row])
        else:
            writer.writerow(['Dosya yolu','Tür','Boyut (bayt)','Tarih','Tarih kaynağı','SHA-256 (yalnız adaylar)','SS aday nedeni','Sorun'])
            for row in get_rows(conn,run_id,mode,limit=None):
                writer.writerow([clean_csv(row[k]) for k in ('path','kind','size','media_date','date_source','sha','screen_reason','issue')])

def quarantine_screens(rows, target_parent, progress=lambda n,t:None):
    """Move only validated screenshot candidates, never unlink or overwrite."""
    parent=Path(target_parent).resolve()
    if not parent.is_dir():
        raise ValueError('Geçerli bir karantina üst klasörü seçin.')
    root=parent/QUARANTINE_DIR
    root.mkdir(exist_ok=True)
    if is_link_or_junction(root):
        raise ValueError('Karantina klasörü bir bağlantı olamaz.')
    batch=root/(dt.datetime.now().strftime('%Y%m%d_%H%M%S')+'_'+uuid.uuid4().hex[:8])
    batch.mkdir()
    plan=[]
    for i,row in enumerate(rows):
        if not screenshot_reason(row['path'],row['kind']): continue
        path=Path(row['path'])
        plan.append({'original':str(path),'stored':f'{i:08d}'+path.suffix,
                     'size':row['size'],'mtime':row['mtime'],'ctime':row['ctime']})
    manifest=batch/'geri_yukleme.json'
    # Persist complete recovery plan before moving anything.
    manifest.write_text(json.dumps({'format':'SMO_SS_1','files':plan},ensure_ascii=False,indent=2),encoding='utf-8')
    moved=[]
    failed=[]
    for i,item in enumerate(plan):
        source=Path(item['original'])
        dest=batch/item['stored']
        try:
            st=source.stat(follow_symlinks=False)
            if not stat.S_ISREG(st.st_mode) or is_link_or_junction(source):
                raise OSError('Normal dosya değil.')
            if (st.st_size,st.st_mtime_ns,st.st_ctime_ns)!=(item['size'],item['mtime'],item['ctime']):
                raise OSError('Tarama sonrası dosya değişmiş; yeniden tarayın.')
            if st.st_dev != batch.stat().st_dev:
                raise OSError('Karantina farklı diskte; kaynak diskte klasör seçin.')
            if dest.exists(): raise OSError('Hedef mevcut.')
            os.rename(source,dest)  # Same filesystem; no copy/delete fallback.
            moved.append(str(source))
        except OSError as e:
            failed.append((str(source),str(e)))
        progress(i+1,len(plan))
    try:
        (batch/'islem_sonucu.json').write_text(json.dumps({'moved':moved,'failed':failed},ensure_ascii=False,indent=2),encoding='utf-8')
    except OSError:
        pass # Recovery plan still exists and destination existence proves a move.
    return str(manifest),moved,failed

def restore_screens(manifest,progress=lambda n,t:None):
    manifest=Path(manifest).resolve()
    if manifest.name!='geri_yukleme.json' or manifest.parent.parent.name!=QUARANTINE_DIR:
        raise ValueError('Programın oluşturduğu geri_yukleme.json dosyasını seçin.')
    data=json.loads(manifest.read_text(encoding='utf-8'))
    if data.get('format')!='SMO_SS_1' or not isinstance(data.get('files'),list):
        raise ValueError('Geçersiz geri yükleme dosyası.')
    moved=[]; errors=[]
    plan=data['files']
    for i,item in enumerate(plan):
        try:
            stored=str(item['stored'])
            original=Path(item['original'])
            if Path(stored).name!=stored or not re.fullmatch(r'[0-9]{8}\.[A-Za-z0-9]+',stored) or not original.is_absolute():
                raise ValueError('Geçersiz kayıt.')
            if not screenshot_reason(str(original),media_kind(str(original))):
                raise ValueError('Ekran görüntüsü adayı değil.')
            source=manifest.parent/stored
            if not source.exists():
                continue # It may never have been moved, or already restored.
            st=source.stat(follow_symlinks=False)
            if is_link_or_junction(source) or not stat.S_ISREG(st.st_mode) or (st.st_size,st.st_mtime_ns)!=(item['size'],item['mtime']):
                raise OSError('Karantina dosyası değişmiş.')
            if original.exists(): raise OSError('Orijinal yol dolu; üzerine yazılmadı.')
            if not original.parent.is_dir(): raise OSError('Orijinal klasör mevcut değil.')
            if original.parent.stat().st_dev!=st.st_dev:
                raise OSError('Orijinal konum başka diskte.')
            os.rename(source,original)
            moved.append(str(original))
        except (OSError,ValueError,KeyError,TypeError) as e:
            errors.append((str(item.get('original','?')) if isinstance(item,dict) else '?',str(e)))
        finally: progress(i+1,len(plan))
    return moved,errors

def open_file(path):
    if os.name=='nt': os.startfile(path)
    elif sys.platform=='darwin': subprocess.Popen(['open',path])
    else: subprocess.Popen(['xdg-open',path])

def tool_command(tool):
    """Use the executable itself for frozen builds and Python for source runs."""
    scripts = {
        'flatten': ('Duzlestir.py',),
        'separate': ('Duzlestir.py', '--ayir'),
        'video': ('VideoKopya.py',),
        'photo': ('FotoBenzer.py',),
        'faces': ('YuzKisiler.py',),
    }
    if tool not in scripts:
        raise ValueError(f'Unknown tool: {tool}')
    if getattr(sys, 'frozen', False):
        return [sys.executable, '--tool', tool]
    script, *args = scripts[tool]
    return [sys.executable, str(Path(__file__).with_name(script)), *args]


def launch_tool(tool):
    env = None
    if getattr(sys, 'frozen', False):
        # Child tools may outlive the inventory window, so they require their
        # own unpacked runtime rather than reusing its temporary files.
        env = dict(os.environ, PYINSTALLER_RESET_ENVIRONMENT='1')
    return subprocess.Popen(tool_command(tool), env=env)


def launch():
    import tkinter as tk
    from tkinter import ttk, filedialog, messagebox
    app=tk.Tk(); app.title(f'{APP_NAME}  •  v{VERSION}')
    app.geometry('1180x760'); app.minsize(840,570)
    app.configure(bg='#f2f5f8')
    style=ttk.Style(app)
    style.theme_use('clam')
    style.configure('TFrame',background='#f2f5f8')
    style.configure('TLabel',background='#f2f5f8',foreground='#25354a',font=('Segoe UI',10))
    style.configure('TButton',font=('Segoe UI',10),padding=8)
    style.configure('Accent.TButton',background='#187d85',foreground='white',font=('Segoe UI',10,'bold'))
    style.map('Accent.TButton',background=[('active','#12666c'),('disabled','#9ab7b9')])
    style.configure('Treeview',rowheight=30,font=('Segoe UI',9),background='white',fieldbackground='white',foreground='#24354a')
    style.configure('Treeview.Heading',font=('Segoe UI',9,'bold'),background='#dde5ec')
    style.configure('TCheckbutton',background='#f2f5f8',font=('Segoe UI',10))
    def open_tool(tool):
        try: launch_tool(tool)
        except OSError as exc: messagebox.showerror(APP_NAME, str(exc), parent=app)
    header=tk.Frame(app,bg='#142a40',padx=22,pady=18); header.pack(fill='x')
    ttk.Button(header,text='Kişiler / yüzler',command=lambda:open_tool('faces')).pack(side='right',padx=5)
    ttk.Button(header,text='Benzer fotoğraflar',command=lambda:open_tool('photo')).pack(side='right',padx=5)
    ttk.Button(header,text='Video kopyaları',command=lambda:open_tool('video')).pack(side='right',padx=5)
    ttk.Button(header,text='Fotoğraf / video ayır',command=lambda:open_tool('separate')).pack(side='right',padx=5)
    ttk.Button(header,text='Tek klasöre topla',command=lambda:open_tool('flatten')).pack(side='right')
    tk.Label(header,text='SMART MEDIA ORGANIZER',bg='#142a40',fg='#ffffff',font=('Segoe UI',17,'bold')).pack(anchor='w')
    tk.Label(header,text='Yerel arşiv envanteri ve birebir kopya analizi  •  Kaynak dosyalar değiştirilmez',bg='#142a40',fg='#bfd3e1',font=('Segoe UI',10)).pack(anchor='w',pady=(3,0))
    body=ttk.Frame(app,padding=(18,12)); body.pack(fill='both',expand=True)
    source=ttk.Frame(body); source.pack(fill='x')
    ttk.Label(source,text='Taranacak klasörler',font=('Segoe UI',11,'bold')).pack(anchor='w')
    root_list=tk.Listbox(source,height=3,font=('Segoe UI',10),bg='white',fg='#24354a',selectmode='extended',highlightthickness=1,highlightbackground='#c7d2dd')
    root_list.pack(side='left',fill='x',expand=True,pady=(5,6))
    source_buttons=ttk.Frame(source); source_buttons.pack(side='left',padx=(8,0))
    def add():
        path=filedialog.askdirectory(title='Arşiv klasörü seçin')
        if path and normalized(path) not in [normalized(x) for x in root_list.get(0,'end')]:
            root_list.insert('end',path)
    def remove():
        for i in reversed(root_list.curselection()): root_list.delete(i)
    add_btn=ttk.Button(source_buttons,text='+ Klasör ekle',command=add); add_btn.pack(fill='x')
    remove_btn=ttk.Button(source_buttons,text='Seçiliyi kaldır',command=remove); remove_btn.pack(fill='x',pady=(3,0))

    controls=ttk.Frame(body); controls.pack(fill='x',pady=(5,8))
    meta=tk.BooleanVar(value=False); recompute=tk.BooleanVar(value=False); hash_var=tk.BooleanVar(value=False)
    metadata=ttk.Checkbutton(controls,text='Fotoğraflarda EXIF tarihini oku',variable=meta)
    metadata.pack(side='left')
    if not Image:
        meta.set(False); metadata.configure(state='disabled')
        ttk.Label(controls,text='(Pillow gerekli)').pack(side='left')
    hash_check=ttk.Checkbutton(controls,text='Birebir kopya (yavaş)',variable=hash_var); hash_check.pack(side='left',padx=(12,0))
    force_check=ttk.Checkbutton(controls,text='Hash yenile',variable=recompute); force_check.pack(side='left',padx=(10,0))
    state={'run':None,'busy':False,'cancel':None,'rows':{},'mode':'all','image':None}
    messages=queue.Queue()

    def begin():
        if state['busy']: return
        roots=list(root_list.get(0,'end'))
        if not roots:
            messagebox.showinfo(APP_NAME,'Önce en az bir arşiv klasörü seçin.'); return
        if not any(os.path.isdir(x) for x in roots):
            messagebox.showerror(APP_NAME,'Seçilen klasörlere erişilemiyor.'); return
        state['busy']=True; state['cancel']=threading.Event()
        update_controls(); set_status('Klasörler taranıyor…')
        progressbar.configure(mode='indeterminate'); progressbar.start(12)
        options=(meta.get(),recompute.get(),hash_var.get())
        def worker():
            try:
                r=scan(roots,cancel=state['cancel'],progress=lambda e:messages.put(('progress',e)),use_metadata=options[0],rehash=options[1],do_hash=options[2])
                messages.put(('done',r))
            except Cancelled: messages.put(('cancel',None))
            except Exception as e: messages.put(('error',str(e)))
        threading.Thread(target=worker,daemon=True).start()
    start_btn=ttk.Button(controls,text='Taramayı başlat',style='Accent.TButton',command=begin); start_btn.pack(side='right')
    stop_btn=ttk.Button(controls,text='Durdur',command=lambda:state['cancel'].set() if state['cancel'] else None); stop_btn.pack(side='right',padx=6)
    progressbar=ttk.Progressbar(body,mode='determinate'); progressbar.pack(fill='x')
    status=tk.StringVar(value='Klasör ekleyin veya bir önceki tarama sonucunu görüntüleyin.')
    ttk.Label(body,textvariable=status,wraplength=1080).pack(fill='x',pady=(4,8))
    def set_status(text): status.set(text)

    cards=ttk.Frame(body); cards.pack(fill='x',pady=(0,10))
    info={}
    for index,(key,label) in enumerate([('n','Medya dosyası'),('total','Toplam boyut'),('screens','SS adayı'),('groups','Kopya grubu'),('potential','Teorik kazanım'),('errors','Okuma hatası')]):
        frame=tk.Frame(cards,bg='white',padx=10,pady=9); frame.grid(row=0,column=index,sticky='nsew',padx=(0,5) if index<5 else 0)
        cards.columnconfigure(index,weight=1)
        tk.Label(frame,text=label,bg='white',fg='#63758a',font=('Segoe UI',9)).pack(anchor='w')
        v=tk.StringVar(value='—'); info[key]=v
        tk.Label(frame,textvariable=v,bg='white',fg='#187d85' if key in ('groups','extra','potential') else '#142a40',font=('Segoe UI',15,'bold')).pack(anchor='w')

    listbar=ttk.Frame(body); listbar.pack(fill='x',pady=(0,6))
    mode_var=tk.StringVar(value='Tüm dosyalar')
    choices={'Tüm dosyalar':'all','Ekran görüntüsü adayları':'screens','Birebir kopyalar':'dups','Fotoğraflar':'images','Videolar':'videos'}
    ttk.Combobox(listbar,textvariable=mode_var,values=list(choices),state='readonly',width=25).pack(side='left')
    search=tk.StringVar()
    ttk.Entry(listbar,textvariable=search,width=30).pack(side='left',padx=7)
    ttk.Label(listbar,text='Dosya yolunda ara').pack(side='left')
    def save_report():
        if not state['run']: return
        mode=choices[mode_var.get()]
        name=filedialog.asksaveasfilename(title='CSV raporu kaydet',defaultextension='.csv',filetypes=[('CSV','*.csv')],initialfile=f'medya_{"kopyalar" if mode=="dups" else mode}.csv')
        if not name: return
        try:
            with connect() as conn: export_csv(conn,state['run'],name,mode)
            messagebox.showinfo(APP_NAME,'CSV raporu kaydedildi. Rapor, gösterim sınırı olmaksızın seçili türün tüm kayıtlarını içerir.')
        except Exception as e: messagebox.showerror(APP_NAME,str(e))
    def save_errors():
        if not state['run']: return
        name=filedialog.asksaveasfilename(title='Hata raporu kaydet',defaultextension='.csv',filetypes=[('CSV','*.csv')],initialfile='medya_tarama_hatalari.csv')
        if name:
            try:
                with connect() as conn: export_csv(conn,state['run'],name,'errors')
                messagebox.showinfo(APP_NAME,'Hata raporu kaydedildi.')
            except Exception as e: messagebox.showerror(APP_NAME,str(e))
    report_btn=ttk.Button(listbar,text='CSV raporu',command=save_report); report_btn.pack(side='right')
    error_btn=ttk.Button(listbar,text='Hata raporu',command=save_errors); error_btn.pack(side='right',padx=(0,5))
    pane=ttk.Panedwindow(body,orient='horizontal'); pane.pack(fill='both',expand=True)
    left=ttk.Frame(pane); right=ttk.Frame(pane,padding=(10,0)); pane.add(left,weight=4); pane.add(right,weight=1)
    cols=('group','name','size','date','source','path')
    tree=ttk.Treeview(left,columns=cols,show='headings',selectmode='extended')
    for c,title,width in zip(cols,['Grup','Dosya adı','Boyut','Tarih','Tarih kaynağı','Klasör'],[80,205,75,145,165,260]):
        tree.heading(c,text=title); tree.column(c,width=width,minwidth=65,stretch=(c in ('name','path')))
    y=ttk.Scrollbar(left,orient='vertical',command=tree.yview); x=ttk.Scrollbar(left,orient='horizontal',command=tree.xview)
    tree.configure(yscrollcommand=y.set,xscrollcommand=x.set)
    y.pack(side='right',fill='y'); x.pack(side='bottom',fill='x'); tree.pack(fill='both',expand=True)
    tree.tag_configure('a',background='#edf7f7'); tree.tag_configure('b',background='#ffffff')
    ttk.Label(right,text='Önizleme',font=('Segoe UI',12,'bold')).pack(anchor='w')
    preview=tk.Label(right,text='Dosya seçin',bg='#e3e9ef',fg='#53677b',width=24,height=10,wraplength=220)
    preview.pack(fill='x',pady=8)
    details=tk.StringVar(value=''); ttk.Label(right,textvariable=details,wraplength=245,justify='left').pack(fill='x')
    def selected():
        selection=tree.selection()
        return state['rows'].get(selection[0]) if selection else None
    def show_preview(event=None):
        row=selected(); state['image']=None
        preview.configure(image='',text='Dosya seçin',width=24,height=10)
        details.set('')
        if not row: return
        details.set(f"{row['kind']}   |   {human(row['size'])}\n{row['media_date'] or 'Tarih yok'}\n{row['date_source']}\n{row['screen_reason']}\n\n{row['path']}")
        if row['kind']=='Fotoğraf' and Image:
            try:
                with Image.open(row['path']) as im:
                    im.thumbnail((225,170))
                    im=ImageOps.exif_transpose(im)
                    state['image']=ImageTk.PhotoImage(im.copy())
                preview.configure(image=state['image'],text='',width=225,height=170)
                return
            except Exception: pass
        preview.configure(text='Video • açmak için çift tıklayın' if row['kind']=='Video' else 'Önizleme kullanılamıyor\nDosyayı açabilirsiniz')
    def launch_selected(event=None):
        row=selected()
        if row:
            try: open_file(row['path'])
            except OSError as e: messagebox.showerror(APP_NAME,str(e))
    ttk.Button(right,text='Dosyayı aç',command=launch_selected).pack(anchor='w',pady=(12,0))
    ttk.Label(right,text='SS adayları dosya / klasör adlarına göre belirlenir. Kesin tespit değildir. Karantina kalıcı silme değildir.',wraplength=245).pack(anchor='w',pady=(8,0))
    def start_quarantine(all_candidates=False):
        if state['busy'] or not state['run']: return
        if mode_var.get()!='Ekran görüntüsü adayları':
            messagebox.showinfo(APP_NAME,'Önce Ekran görüntüsü adayları görünümünü seçin.')
            return
        if all_candidates:
            with connect() as conn: rows=[dict(r) for r in get_rows(conn,state['run'],'screens',limit=None)]
        else:
            rows=[state['rows'][i] for i in tree.selection() if i in state['rows'] and state['rows'][i]['screen_reason']]
        if not rows:
            messagebox.showinfo(APP_NAME,'Karantinaya alınacak SS adayı yok.'); return
        if not messagebox.askyesno(APP_NAME,f'{len(rows)} ekran görüntüsü adayı ({human(sum(r["size"] for r in rows))}) taşınacak.\nBu liste dosya ve klasör adlarına göre oluşturuldu; normal fotoğraflar bulunabilir.\nKalıcı silme yok. Seçili dosyaları gerçekten karantinaya almak istiyor musunuz?'):
            return
        target=filedialog.askdirectory(title='Kaynak dosyalarla AYNI diskten bir karantina üst klasörü seçin')
        if not target: return
        state['busy']=True; update_controls()
        def worker():
            try:
                result=quarantine_screens(rows,target,lambda n,t:messages.put(('move_progress',(n,t))))
                messages.put(('quarantine_done',result))
            except Exception as e: messages.put(('error',str(e)))
        threading.Thread(target=worker,daemon=True).start()
    def start_restore():
        if state['busy']: return
        manifest=filedialog.askopenfilename(title='Karantina geri yükleme dosyasını seçin',filetypes=[('Geri yükleme dosyası','*.json')])
        if not manifest or not messagebox.askyesno(APP_NAME,'Karantinadaki mevcut dosyaları orijinal yerlerine geri taşımak istiyor musunuz? Var olan dosyaların üzerine yazılmayacak.'): return
        state['busy']=True; update_controls()
        def worker():
            try: messages.put(('restore_done',restore_screens(manifest,lambda n,t:messages.put(('move_progress',(n,t))))))
            except Exception as e: messages.put(('error',str(e)))
        threading.Thread(target=worker,daemon=True).start()
    quarantine_btn=ttk.Button(right,text='Seçili SS → karantina',command=start_quarantine); quarantine_btn.pack(fill='x',pady=(5,2))
    all_ss_btn=ttk.Button(right,text='Tüm SS adayları → karantina',command=lambda:start_quarantine(True)); all_ss_btn.pack(fill='x',pady=2)
    restore_btn=ttk.Button(right,text='Karantinadan geri yükle',command=start_restore); restore_btn.pack(fill='x',pady=2)

    tree.bind('<<TreeviewSelect>>',show_preview); tree.bind('<Double-1>',launch_selected)
    bottom=tk.StringVar(value=''); ttk.Label(body,textvariable=bottom).pack(anchor='w',pady=(5,0))
    def populate(*args):
        if not state['run'] or state['busy']: return
        mode=choices[mode_var.get()]
        try:
            with connect() as conn:
                rows=list(get_rows(conn,state['run'],mode,search.get(),limit=2001))
                stats_row=stats(conn,state['run'])
            for k,v in info.items():
                val=stats_row[k]
                v.set('Taranmadı' if k in ('groups','potential') and not stats_row['hash_done'] else human(val) if k in ('total','potential') else f'{val:,}'.replace(',','.'))
            tree.delete(*tree.get_children()); state['rows'].clear()
            group_no=0; previous=None
            for i,row in enumerate(rows[:2000]):
                key=(row['sha'],row['size'])
                if mode=='dups' and key!=previous: group_no+=1; previous=key
                group=row['sha'][:8] if mode=='dups' else '—'
                item=tree.insert('','end',values=(group,Path(row['path']).name,human(row['size']),row['media_date'],row['screen_reason'] if mode=='screens' else row['date_source'],str(Path(row['path']).parent)),tags=('a' if group_no%2 else 'b',))
                state['rows'][item]=dict(row)
            bottom.set(f'{min(len(rows),2000)} kayıt gösteriliyor.'+(' İlk 2.000 kayıt; tümü CSV raporunda.' if len(rows)>2000 else ''))
            show_preview()
        except Exception as e: messagebox.showerror(APP_NAME,str(e))
    def update_controls():
        for widget in (start_btn,add_btn,remove_btn,force_check,hash_check):
            widget.configure(state='disabled' if state['busy'] else 'normal')
        metadata.configure(state='normal' if not state['busy'] and Image else 'disabled')
        stop_btn.configure(state='normal' if state['busy'] and state['cancel'] is not None else 'disabled')
        restore_btn.configure(state='disabled' if state['busy'] else 'normal')
        for widget in (report_btn,error_btn,quarantine_btn,all_ss_btn):
            widget.configure(state='normal' if state['run'] and not state['busy'] else 'disabled')
    mode_var.trace_add('write',populate)
    pending=[None]
    def delayed(*args):
        if pending[0]: app.after_cancel(pending[0])
        pending[0]=app.after(300,populate)
    search.trace_add('write',delayed)
    def poll():
        while True:
            try: kind,data=messages.get_nowait()
            except queue.Empty: break
            if kind=='move_progress':
                n,t=data; progressbar.configure(mode='determinate',maximum=max(1,t),value=n); set_status(f'Karantina işlemi: {n}/{t}')
            elif kind=='progress':
                p=data
                if p['stage']=='SHA-256':
                    progressbar.stop(); progressbar.configure(mode='determinate',maximum=max(1,p['hash_bytes']),value=p['done_bytes'])
                    set_status(f"Kopya analizi: {p['checked']}/{p['candidates']} aday • {human(p['done_bytes'])} / {human(p['hash_bytes'])} • {p['errors']} hata")
                elif p['stage']=='Envanter':
                    set_status(f"Envanter: {p['count']:,} medya • {human(p['total'])} • {p['errors']} hata")
            else:
                progressbar.stop(); progressbar.configure(mode='determinate',maximum=100,value=100 if kind=='done' else 0)
                state['busy']=False; state['cancel']=None
                if kind=='quarantine_done':
                    manifest,moved,failed=data
                    try:
                        with connect() as conn:
                            conn.executemany('DELETE FROM files WHERE run_id=? AND path=?',((state['run'],path) for path in moved))
                    except Exception: pass
                    populate(); set_status(f'{len(moved)} taşındı; {len(failed)} taşınamadı.')
                    messagebox.showinfo(APP_NAME,f'{len(moved)} dosya karantinaya alındı; {len(failed)} taşınamadı.\nGeri yükleme dosyası:\n{manifest}'+('\nAyrıntılar: islem_sonucu.json' if failed else ''))
                elif kind=='restore_done':
                    moved,failed=data
                    set_status(f'{len(moved)} geri yüklendi; {len(failed)} hata. Arşivi yeniden tarayın.')
                    messagebox.showinfo(APP_NAME,f'{len(moved)} dosya geri yüklendi; {len(failed)} hata.\n'+('\n'.join(f'{p}: {e}' for p,e in failed[:5]) if failed else 'Envanteri güncellemek için tekrar tarayın.'))
                elif kind=='done':
                    state['run']=data; mode_var.set('Ekran görüntüsü adayları'); set_status('Tarama tamamlandı. Ekran görüntüsü adayları veya birebir kopyalar görünümüne geçebilirsiniz.')
                    populate()
                elif kind=='cancel': set_status('Tarama iptal edildi. Önceki tamamlanmış sonuç korundu.')
                else: set_status('Tarama başarısız oldu.'); messagebox.showerror(APP_NAME,data)
                update_controls()
        app.after(150,poll)
    def on_close():
        if state['busy']:
            if state['cancel'] is None:
                messagebox.showinfo(APP_NAME,'Taşıma / geri yükleme tamamlanana kadar bekleyin.'); return
            if messagebox.askyesno(APP_NAME,'Tarama sürüyor. Taramayı iptal etmek ister misiniz?'):
                state['cancel'].set(); set_status('İptal ediliyor; tarama durduğunda pencereyi kapatın.')
            return
        app.destroy()
    try:
        with connect() as conn: state['run']=latest_run(conn)
        populate()
        if state['run']: set_status('Son tamamlanan tarama yüklendi. Yeni klasör ekleyerek tekrar tarayabilirsiniz.')
    except Exception as e: set_status(f'Yerel veritabanı açılamadı: {e}')
    update_controls(); app.protocol('WM_DELETE_WINDOW',on_close); app.after(150,poll); app.mainloop()

if __name__=='__main__':
    launch()
