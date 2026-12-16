from pathlib import Path
import tempfile
import threading
import shutil
from PIL import Image,ImageDraw
import FotoBenzer as mod
from FotoBenzer import scan_photos,similar_groups,selection_plan,suggest_marks,quarantine,restore

def tests():
    with tempfile.TemporaryDirectory() as tmp:
        root=Path(tmp)/'FOTOGRAFLAR';root.mkdir()
        cache=Path(tmp)/'cache.sqlite'
        image=Image.new('RGB',(480,320),(219,205,175));d=ImageDraw.Draw(image)
        d.rectangle((10,80,160,280),fill=(33,77,137))
        d.ellipse((200,30,390,210),fill=(210,62,45))
        d.polygon([(100,60),(300,300),(450,50)],fill=(80,160,95))
        original=root/'orijinal.png';image.save(original)
        copy=root/'yeniden_adlandirilmis.png';shutil.copy2(original,copy)
        small=root/'kucuk.jpg';image.resize((240,160)).save(small,quality=85)
        other=root/'farkli.png';Image.new('RGB',(480,320),(10,10,10)).save(other)
        bad=root/'raw.nef';bad.write_bytes(b'unsupported')
        result=scan_photos(root,cache,preset='Dengeli')
        assert len(result['rows'])==5,result
        assert len(result['exact'])==1 and set(result['exact'][0]['members'])=={str(original),str(copy)},result
        assert any({str(original),str(copy),str(small)}<=set(g['members']) for g in result['similar']),result['similar']
        assert all(str(other) not in g['members'] for g in result['similar'])
        assert len(result['decode_errors'])==1
        suggested=suggest_marks(result,'similar')
        assert suggested
        assert all(set(g['members'])-suggested for g in result['similar']+result['exact'])
        assert selection_plan(result,suggested)['entries']
        # Similarity group may contain an entire exact group; retain a
        # representative of both even in that overlapping case.
        overlap={'exact':[{'members':['A','B'],'recommended':'A'}],
                 'similar':[{'members':['A','B','C'],'recommended':'C'}]}
        assert suggest_marks(overlap,'similar')=={'B'}
        # Verify no image content is changed during scan.
        original_bytes=original.read_bytes();small_bytes=small.read_bytes()
        # cache is read on subsequent scan, exact SHA stored.
        result2=scan_photos(root,cache,preset='Dengeli')
        assert result2['cache_hits']==4,result2
        # Strong protection against marking all exact members.
        try:selection_plan(result,{str(original),str(copy)})
        except ValueError:pass
        else:raise AssertionError('all exact members allowed')
        plan=selection_plan(result,{str(copy),str(small)})
        out=quarantine(plan,threading.Event(),lambda n,t:None)
        assert out['moved']==2 and not out['failed'],out
        assert original.exists() and other.exists() and not copy.exists() and not small.exists()
        assert original.read_bytes()==original_bytes
        # quarantine must not be scanned as input
        after=scan_photos(root,cache)
        assert len(after['rows'])==3,after
        copy.write_bytes(b'other existing file')
        returned=restore(out['manifest'],threading.Event(),lambda n,t:None)
        assert returned['restored']==1 and len(returned['failed'])==1,returned
        assert copy.read_bytes()==b'other existing file' and small.read_bytes()==small_bytes
        copy.unlink()
        returned=restore(out['manifest'],threading.Event(),lambda n,t:None)
        assert returned['restored']==1 and copy.read_bytes()==original_bytes
        # optional pure-Python DCT path
        old=mod.np;mod.np=None
        try: assert mod.pil_features(original)['width']==480
        finally:mod.np=old
    print('PASS: renamed exact copy, recompressed/resized similarity, different image excluded, unsupported format handling, cache, selection safety, quarantine/restore, no overwrite, pure Python DCT.')
if __name__=='__main__':tests()
