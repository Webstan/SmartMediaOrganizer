from pathlib import Path
import tempfile
import threading
from Duzlestir import build_plan, execute_plan, restore_plan, CATEGORIES, export_plan

def tests():
    with tempfile.TemporaryDirectory() as temp:
        root=Path(temp)/'TOPLANAN_MEDYA'; root.mkdir()
        inner=root/'sub'; inner.mkdir()
        photos=root/CATEGORIES['Fotoğraf']; photos.mkdir()
        videos=root/CATEGORIES['Video']; videos.mkdir()
        existing=photos/'IMG.jpg'; existing.write_bytes(b'existing')
        existing_video=videos/'MOV.MP4'; existing_video.write_bytes(b'prior video')
        data={
            root/'IMG.JPG':b'original image',
            inner/'IMG.jpg':b'other image',
            root/'IMG_001.jpg':b'preferred name',
            root/'MOV.mp4':b'movie',
            root/'Photo.png':b'picture',
            inner/'clip.mov':b'clip',
        }
        for p,contents in data.items(): p.write_bytes(contents)
        old_log=root/'SMO_Duzlestirme_old.json'; old_log.write_text('old journal')
        other=root/'notes.txt'; other.write_text('untouched')
        plan=build_plan(root,root,separate=True)
        assert len(plan['files'])==6,plan
        assert plan['rename_count']==3,plan
        assert all(r['target_folder']==CATEGORIES[r['kind']] for r in plan['files'])
        assert all(p.exists() for p in data)
        report=root/'plan.csv'; export_plan(plan,report)
        assert 'FOTOGRAFLAR' in report.read_text(encoding='utf-8-sig')
        result=execute_plan(plan)
        assert result['moved']==6 and result['failed']==0,result
        assert existing.read_bytes()==b'existing'
        assert existing_video.read_bytes()==b'prior video'
        assert old_log.read_text()=='old journal' and other.read_text()=='untouched'
        assert len(build_plan(root,root,separate=True)['files'])==0
        for row in plan['files']:
            original=Path(row['source'])
            new_path=root/row['target_folder']/row['target_name']
            assert not original.exists()
            assert new_path.read_bytes()==data[original]
        restored=restore_plan(result['manifest'])
        assert restored['restored']==6 and restored['failed']==0,restored
        assert all(p.read_bytes()==content for p,content in data.items())
        # category folder conflict is rejected without changing files
        otherroot=Path(temp)/'Photo2'; otherroot.mkdir()
        (otherroot/'photo.jpg').write_bytes(b'test')
        (otherroot/'FOTOGRAFLAR').write_text('not directory')
        try: build_plan(otherroot,otherroot,separate=True)
        except ValueError: pass
        else: raise AssertionError('category destination conflict not detected')
        assert (otherroot/'photo.jpg').exists()
    print('PASS: photo/video separation, existing folders, duplicate names, untouched sidecar files, rerun idempotence, restore and category path conflict.')
if __name__=='__main__': tests()
