from pathlib import Path
import tempfile
import os
import threading
from PIL import Image
from YuzKisiler import scan_faces,cluster_faces,set_labels,make_export_plan,export_folders,OUTPUT

class FakeEngine:
    def __init__(self):self.calls=0
    def extract(self,path):
        self.calls+=1
        labels={'a.jpg':[[1,0,0,0],[0,1,0,0]],'b.jpg':[[.99,.02,0,0]],'c.jpg':[[0,.98,.03,0]],'none.jpg':[]}
        return [{'box':[.1+i*.4,.1,.3+i*.4,.5],'score':.99-i*.01,'embedding':v} for i,v in enumerate(labels[Path(path).name])]
def tests():
    with tempfile.TemporaryDirectory() as tmp:
        root=Path(tmp)/'FOTOGRAFLAR';root.mkdir()
        db=Path(tmp)/'test.sqlite'
        for i,p in enumerate(('a.jpg','b.jpg','c.jpg','none.jpg')):
            Image.new('RGB',(100,100),(i*50,20,30)).save(root/p)
        original={p:p.read_bytes() for p in root.glob('*.jpg')}
        engine=FakeEngine();r=scan_faces(root,db,engine=engine)
        assert r['photos']==4 and len(r['faces'])==4 and r['no_face']==1 and engine.calls==4
        groups=cluster_faces(r['faces'])
        assert len(groups)==2,groups
        assert sorted(len(g['photos']) for g in groups)==[2,2]
        group1=next(g for g in groups if str(root/'b.jpg') in g['photos'])
        group2=next(g for g in groups if str(root/'c.jpg') in g['photos'])
        assert not make_export_plan(r,groups)['count']
        set_labels(group1['faces'],'Kişi A',db);set_labels(group2['faces'],'Kişi B',db)
        groups=cluster_faces(r['faces'])
        plan=make_export_plan(r,groups)
        assert plan['count']==4
        result=export_folders(plan,'link')
        assert result['created']==4 and not result['failed'],result
        target=root/OUTPUT
        assert os.path.samefile(root/'a.jpg',target/'Kişi A'/'a.jpg')
        assert os.path.samefile(root/'a.jpg',target/'Kişi B'/'a.jpg')
        assert all(p.read_bytes()==content for p,content in original.items())
        # Hardlink creation changes ctime on POSIX but cache/labels remain valid.
        engine2=FakeEngine();r2=scan_faces(root,db,engine=engine2)
        assert r2['photos']==4 and r2['cache_hits']==4 and engine2.calls==0,r2
        assert all(f['label'] for f in r2['faces'])
        groups2=cluster_faces(r2['faces'])
        assert len(groups2)==2
        rerun=export_folders(make_export_plan(r2,groups2),'link')
        assert rerun['created']==0 and rerun['skipped']==4,rerun
        # Copy mode on new named folders, no overwrites.
        set_labels(groups2[0]['faces'],'Kopya A',db)
        groups3=cluster_faces(r2['faces'])
        copy_plan=make_export_plan(r2,[g for g in groups3 if g['label']=='Kopya A'])
        copied=export_folders(copy_plan,'copy')
        assert copied['created']==2 and not copied['failed'],copied
        assert all(p.read_bytes()==content for p,content in original.items())
        assert export_folders(copy_plan,'copy')['skipped']==2
    print('PASS: synthetic face groups, multi-person photos, manual labels, cache persistence, hardlinks, same photo in two folders, no original modifications, safe copy and rerun.')
if __name__=='__main__':tests()
