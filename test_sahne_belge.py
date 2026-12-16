from pathlib import Path
import tempfile
import threading
from PIL import Image,ImageDraw,ImageFont
from FotoBenzer import scan_photos,similar_groups,selection_plan,quarantine,restore,sequence_key,document_reason,scene_match

def make_scene(pos,rot=False):
    im=Image.new('RGB',(500,320),(237,163,57));d=ImageDraw.Draw(im)
    for x in range(25,500,55):
        for y in range(25,300,48):
            d.ellipse((x-5,y-5,x+5,y+5),fill=(255,239,156))
    x=pos
    d.ellipse((x-17,89,x+17,123),fill=(75,42,31))
    d.rectangle((x-26,124,x+26,246),fill=(25,25,25))
    d.polygon([(x+28,120),(x+10,260),(x+108,260),(x+60,120)],fill=(235,227,202))
    if rot:im=im.transpose(Image.Transpose.ROTATE_90)
    return im

def tests():
    with tempfile.TemporaryDirectory() as temp:
        root=Path(temp)/'FOTOGRAFLAR';root.mkdir();db=Path(temp)/'cache.sqlite'
        make_scene(130).save(root/'MM (61).jpg',quality=94)
        make_scene(170,True).save(root/'MM (60).jpg',quality=90)
        make_scene(205).save(root/'MM (59).jpg',quality=90)
        Image.new('RGB',(500,320),(18,88,170)).save(root/'MM (58).jpg')
        doc=Image.new('RGB',(620,850),'white');d=ImageDraw.Draw(doc)
        try:font=ImageFont.truetype('DejaVuSans.ttf',19)
        except OSError:
            try:font=ImageFont.truetype('arial.ttf',19)
            except OSError:font=ImageFont.load_default(size=19)
        for i in range(28):
            d.text((35,30+i*28),f'Satir {i:02d}: Ornek belge aciklama 123456',fill='black',font=font)
        docpath=root/'IMG_9001.png';doc.save(docpath)
        named=root/'fatura_2026.png';Image.new('RGB',(620,850),'white').save(named)
        assert sequence_key(root/'MM (61).jpg')[1]==61
        result=scan_photos(root,db,preset='Seri/Sahne')
        expected={str(root/f'MM ({i}).jpg') for i in (59,60,61)}
        assert any(expected<=set(g['members']) for g in result['similar']),result['similar']
        assert all(str(root/'MM (58).jpg') not in g['members'] for g in result['similar'])
        docs={g['recommended'] for g in result['documents']}
        assert str(docpath) in docs,(docs,document_reason(docpath,doc))
        assert str(named) in docs
        assert not (expected&docs),docs
        try:selection_plan(result,{str(docpath)})
        except ValueError:pass
        else:raise AssertionError('document selection requires explicit approval')
        plan=selection_plan(result,docs,docs)
        assert len(plan['entries'])==2 and all(x['document_candidate'] for x in plan['entries'])
        original={p:p.read_bytes() for p in [docpath,named]}
        moved=quarantine(plan,threading.Event(),lambda n,t:None)
        assert moved['moved']==2 and not moved['failed'],moved
        restore_result=restore(moved['manifest'],threading.Event(),lambda n,t:None)
        assert restore_result['restored']==2 and all(p.read_bytes()==b for p,b in original.items())
    print('PASS: sequential filenames, changed framing and rotated scene, unrelated photo excluded, document text layout/name, explicit document mark, quarantine and restore.')
if __name__=='__main__':tests()
