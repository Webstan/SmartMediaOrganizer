import csv
import hashlib
import sqlite3
import tempfile
import threading
from pathlib import Path
from SmartMediaOrganizer import scan, connect, stats, get_rows, export_csv, Cancelled, latest_run, quarantine_screens, restore_screens, screenshot_reason, media_kind

def run_tests():
    with tempfile.TemporaryDirectory() as tmp:
        base=Path(tmp)
        root=base/'Arşiv'
        nested=root/'2024'/'Alt klasör'
        nested.mkdir(parents=True)
        originals={
            root/'IMG_001.jpg':b'abcdef',
            nested/'yeniden_adlandirilmis.JPG':b'abcdef',
            nested/'ayni_boyut_farkli.jpg':b'123456',
            root/'video.mp4':b'video with different size',
            root/'ignored.txt':b'abcdef',
            nested/'empty.png':b'',
        }
        for p,content in originals.items(): p.write_bytes(content)
        database=base/'index.sqlite3'
        # A SQLite transaction context normally does not close its connection.
        # Explicitly verify close, commit and rollback on every platform.
        with connect(database) as db:
            db.execute('CREATE TABLE close_test(value INTEGER)')
            db.execute('INSERT INTO close_test VALUES (1)')
        try:
            db.execute('SELECT 1')
        except sqlite3.ProgrammingError:
            pass
        else:
            raise AssertionError('Connection remained open after context exit')
        try:
            with connect(database) as db:
                db.execute('INSERT INTO close_test VALUES (2)')
                raise ValueError('rollback test')
        except ValueError:
            pass
        try:
            db.execute('SELECT 1')
        except sqlite3.ProgrammingError:
            pass
        else:
            raise AssertionError('Connection remained open after exceptional exit')
        with connect(database) as db:
            assert [r[0] for r in db.execute('SELECT value FROM close_test')]==[1]
            db.execute('DROP TABLE close_test')
        # All handles must be released for Windows to rename the database.
        renamed=database.with_suffix('.renamed')
        database.rename(renamed)
        renamed.rename(database)
        events=[]
        run=scan([root,nested],database,progress=events.append,use_metadata=False,do_hash=True)
        with connect(database) as db:
            s=stats(db,run)
            assert s['n']==5,s
            assert s['images']==4 and s['videos']==1,s
            assert s['groups']==1 and s['extra']==1 and s['potential']==6,s
            dup=list(get_rows(db,run,'dups'))
            assert len(dup)==2
            assert all(r['sha']==hashlib.sha256(b'abcdef').hexdigest() for r in dup)
            report=base/'duplicates.csv'
            export_csv(db,run,report,'dups')
            with report.open(encoding='utf-8-sig') as f:
                assert len(list(csv.reader(f,delimiter=';')))==3
        events2=[]
        run2=scan([root],database,progress=events2.append,use_metadata=False,do_hash=True)
        assert events2[-1]['cached']==3,events2[-1]
        event=threading.Event(); event.set()
        try: scan([root],database,cancel=event,use_metadata=False,do_hash=True)
        except Cancelled: pass
        else: raise AssertionError('Cancel did not stop scan')
        with connect(database) as db:
            assert latest_run(db)==run2
        for p,content in originals.items(): assert p.read_bytes()==content
        changed=nested/'yeniden_adlandirilmis.JPG'
        changed.write_bytes(b'zyxwvu')
        run3=scan([root],database,use_metadata=False,do_hash=True)
        with connect(database) as db:
            assert stats(db,run3)['groups']==0
        ss_dir=root/'Screenshots'; ss_dir.mkdir()
        ss1=root/'Screenshot_20261216.png'; ss1.write_bytes(b'example screenshot')
        ss2=ss_dir/'renamed.jpg'; ss2.write_bytes(b'other screenshot')
        ss3=root/'Ekran görüntüsü 2026.png'; ss3.write_bytes(b'example 3')
        normal=root/'screening_photo.jpg'; normal.write_bytes(b'not screenshot')
        smart=root/'SmartSelect_20261216.jpg'; smart.write_bytes(b'smart')
        ss4=root/'SS_20261216.png'; ss4.write_bytes(b'ss')
        assert not screenshot_reason(str(normal),media_kind(str(normal)))
        fast=scan([root],database,use_metadata=False,do_hash=False)
        with connect(database) as db:
            s=stats(db,fast)
            assert s['screens']==5 and not s['hash_done'],s
            rows=[dict(r) for r in get_rows(db,fast,'screens',limit=None)]
            assert {Path(r['path']).name for r in rows}=={x.name for x in [ss1,ss2,ss3,smart,ss4]}
            assert not list(get_rows(db,fast,'dups'))
        original_data={p:p.read_bytes() for p in [ss1,ss2,ss3,smart,ss4]}
        ss4.write_bytes(b'changed since scan')
        manifest,moved,failed=quarantine_screens(rows,root)
        assert len(moved)==4 and len(failed)==1,(moved,failed)
        assert ss4.exists() and normal.exists()
        assert not ss1.exists() and not ss2.exists()
        next_scan=scan([root],database,use_metadata=False,do_hash=False)
        with connect(database) as db: assert stats(db,next_scan)['screens']==1
        # Restore must refuse to overwrite newly created original paths.
        ss1.write_bytes(b'new file')
        restored,errors=restore_screens(manifest)
        assert len(restored)==3 and len(errors)==1,(restored,errors)
        assert ss1.read_bytes()==b'new file'
        assert ss2.read_bytes()==original_data[ss2]
        ss1.unlink()
        restored,errors=restore_screens(manifest)
        assert restored==[str(ss1)] and not errors
        assert ss1.read_bytes()==original_data[ss1]
        assert ss3.read_bytes()==original_data[ss3]
        assert smart.read_bytes()==original_data[smart]
        print('PASS: fast scan, screenshot filename and folder heuristics, quarantine skips changed file, quarantine excluded from scan, restore no overwrite.')
        print('PASS: recursive scan, overlapping roots, renamed exact duplicate, distinct same-size file, CSV, cache, cancellation, changed file, originals intact.')
if __name__=='__main__':
    run_tests()
