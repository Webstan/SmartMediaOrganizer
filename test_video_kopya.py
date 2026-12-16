from pathlib import Path
import tempfile
import threading
from VideoKopya import scan_videos,create_manifest,restore_manifest,purge_manifest,QDIR

def tests():
    with tempfile.TemporaryDirectory() as tmp:
        root=Path(tmp)/'VIDEOLAR'; root.mkdir()
        inner=root/'nested'; inner.mkdir()
        big=b'x'*(2*1024*1024)
        modified=bytearray(big); modified[500000]=ord('y')
        data={
            root/'film.mp4':big,
            root/'film_001.mp4':big,
            inner/'renamed.mov':big,
            root/'same-size-but-different.mp4':bytes(modified),
            root/'small.mp4':b'hello',
            root/'other.mp4':b'world',
            root/'photo.jpg':b'hello',
        }
        for p,content in data.items():p.write_bytes(content)
        q=root/QDIR; q.mkdir()
        (q/'excluded.mp4').write_bytes(big)
        plan=scan_videos(root)
        assert plan['videos']==6 and plan['same_size_candidates']==6,plan
        assert plan['extras']==2 and len(plan['groups'])==1,plan
        assert plan['groups'][0]['keep']['path']==str(root/'film.mp4')
        assert {x['path'] for x in plan['groups'][0]['copies']}=={str(root/'film_001.mp4'),str(inner/'renamed.mov')}
        assert plan['potential']==2*len(big)
        result=create_manifest(plan,threading.Event(),lambda n,t:None)
        assert result['moved']==2 and not result['failed'],result
        assert (root/'film.mp4').read_bytes()==big
        assert (root/'same-size-but-different.mp4').read_bytes()==bytes(modified)
        assert (root/'photo.jpg').read_bytes()==b'hello'
        assert not (root/'film_001.mp4').exists()
        # restore: if one original name occupied, never overwrite
        (root/'film_001.mp4').write_bytes(b'new')
        restored=restore_manifest(result['manifest'],threading.Event(),lambda n,t:None)
        assert restored['restored']==1 and len(restored['failed'])==1,restored
        assert (root/'film_001.mp4').read_bytes()==b'new'
        (root/'film_001.mp4').unlink()
        restored=restore_manifest(result['manifest'],threading.Event(),lambda n,t:None)
        assert restored['restored']==1 and not restored['failed'],restored
        assert all(p.read_bytes()==content for p,content in data.items())
        # new quarantine then permanent remove exact duplicates only
        plan=scan_videos(root)
        result=create_manifest(plan,threading.Event(),lambda n,t:None)
        deletion=purge_manifest(result['manifest'],threading.Event(),lambda n,t:None)
        assert deletion['removed']==2 and not deletion['failed'],deletion
        assert all(p.exists() for p in [root/'film.mp4',root/'same-size-but-different.mp4',root/'small.mp4',root/'other.mp4',root/'photo.jpg'])
        assert scan_videos(root)['extras']==0
        # change keeper after quarantine: purge must preserve quarantine copy
        (root/'film_001.mp4').write_bytes(big)
        plan=scan_videos(root)
        result=create_manifest(plan,threading.Event(),lambda n,t:None)
        (root/'film.mp4').write_bytes(bytes(modified))
        deletion=purge_manifest(result['manifest'],threading.Event(),lambda n,t:None)
        assert deletion['removed']==0 and len(deletion['failed'])==1,deletion
        assert list(Path(result['manifest']).parent.glob('*.mp4'))
    print('PASS: same-size different content protected, renamed exact video, sample collision, keep one, quarantine/restore without overwrite, verified permanent purge, changed keeper prevents purge.')
if __name__=='__main__': tests()
