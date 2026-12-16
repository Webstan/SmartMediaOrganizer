from pathlib import Path
import tempfile
import threading
from Duzlestir import build_plan, execute_plan, restore_plan, OUTPUT_NAME

def tests():
    with tempfile.TemporaryDirectory() as temp:
        root=Path(temp)/'Arşiv'; root.mkdir()
        a=root/'A'; b=root/'B'/'C'; a.mkdir(); b.mkdir(parents=True)
        target=root/OUTPUT_NAME; target.mkdir()
        data={
            a/'IMG.jpg':b'first',
            b/'IMG.JPG':b'second-bigger',
            a/'IMG_001.jpg':b'original suffix',
            b/'IMG_002.jpg':b'original suffix 2',
            a/'same.jpg':b'abc',
            b/'same.jpg':b'xyz',
            root/'video.mp4':b'video bytes',
            b/'other.txt':b'not media',
        }
        for p,content in data.items(): p.write_bytes(content)
        existing=target/'IMG.jpg'; existing.write_bytes(b'already there')
        quarantine=root/'SmartMediaOrganizer_SS_Karantina'; quarantine.mkdir()
        (quarantine/'Screenshot.png').write_bytes(b'quarantined')
        plan=build_plan(root,target)
        assert len(plan['files'])==7,plan
        names=[r['target_name'].casefold() for r in plan['files']]
        assert len(names)==len(set(names))
        assert 'img.jpg' not in names
        assert {'img_001.jpg','img_002.jpg'}.issubset(set(names))
        assert 'img_003.jpg' in names and 'img_004.jpg' in names,names
        assert plan['rename_count']==3,plan
        assert all(p.exists() for p in data)
        assert existing.read_bytes()==b'already there'
        result=execute_plan(plan)
        assert result['moved']==7 and result['failed']==0,result
        assert existing.read_bytes()==b'already there'
        for row in plan['files']:
            source=Path(row['source'])
            assert not source.exists()
            assert (target/row['target_name']).read_bytes()==data[source]
        assert (b/'other.txt').exists()
        assert (quarantine/'Screenshot.png').exists()
        first=Path(plan['files'][0]['source']); first.write_bytes(b'new original')
        restored=restore_plan(result['manifest'])
        assert restored['restored']==6 and restored['failed']==1,restored
        assert first.read_bytes()==b'new original'
        first.unlink()
        recovered=restore_plan(result['manifest'])
        assert recovered['restored']==1,recovered
        assert all(p.read_bytes()==content for p,content in data.items())
        # User changes destination after planning: never overwrite.
        plan2=build_plan(root,target)
        row=plan2['files'][0]; colliding=target/row['target_name']
        colliding.write_bytes(b'new file at target')
        result2=execute_plan(plan2)
        assert result2['failed']==1 and colliding.read_bytes()==b'new file at target'
        assert Path(row['source']).exists()
        restore2=restore_plan(result2['manifest'])
        assert restore2['restored']==6
        assert colliding.read_bytes()==b'new file at target'
        # Root itself can be selected as destination while existing root items stay.
        rootplan=build_plan(root,root)
        assert all(Path(r['source']).parent!=root for r in rootplan['files'])
        # Cancellation before execution leaves files intact and no move occurs.
        cancel=threading.Event(); cancel.set()
        cancelplan=build_plan(root,root/'NEW_OUTPUT')
        cancelled=execute_plan(cancelplan,cancel)
        assert cancelled['moved']==0 and cancelled['cancelled']
        assert all(Path(r['source']).exists() for r in cancelplan['files'])
    print('PASS: nested folders, case-insensitive collisions, different/equal sizes, protected preexisting names, reserved suffixes, all media preserved, undo, no overwrite after plan, root destination, cancellation.')
if __name__=='__main__': tests()
