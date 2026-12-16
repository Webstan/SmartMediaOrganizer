# -*- coding: utf-8 -*-
"""Download only the verified official OpenCV models, never user images."""
import hashlib
import os
import sys
import urllib.request
from pathlib import Path
from SmartMediaOrganizer import DATA_DIR

MODEL_DIR=DATA_DIR/'face_models'
MODELS=[
 ('face_detection_yunet','face_detection_yunet_2023mar.onnx',232589,'8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4'),
 ('face_recognition_sface','face_recognition_sface_2021dec.onnx',38696353,'0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79'),
]
def verify(path,size,digest):
    try:
        if Path(path).stat().st_size!=size:return False
        h=hashlib.sha256()
        with open(path,'rb') as f:
            for chunk in iter(lambda:f.read(1024*1024),b''):h.update(chunk)
        return h.hexdigest()==digest
    except OSError:return False
def paths():
    return [MODEL_DIR/m[1] for m in MODELS]
def verify_all():
    return all(verify(MODEL_DIR/name,size,digest) for _,name,size,digest in MODELS)
def install():
    MODEL_DIR.mkdir(parents=True,exist_ok=True)
    for folder,name,size,digest in MODELS:
        dst=MODEL_DIR/name
        if verify(dst,size,digest):print(name,'doğrulandı.');continue
        temp=dst.with_suffix('.part')
        urls=[
            f'https://media.githubusercontent.com/media/opencv/opencv_zoo/main/models/{folder}/{name}',
            f'https://huggingface.co/opencv/opencv_zoo/resolve/main/models/{folder}/{name}',
        ]
        for url in urls:
            try:
                print('İndiriliyor:',name,flush=True)
                n=0;h=hashlib.sha256()
                with urllib.request.urlopen(urllib.request.Request(url,headers={'User-Agent':'SmartMediaOrganizer/0.7'}),timeout=60) as response, open(temp,'wb') as f:
                    while True:
                        b=response.read(1024*1024)
                        if not b:break
                        n+=len(b)
                        if n>size:raise ValueError('Model beklenenden büyük.')
                        f.write(b);h.update(b)
                if n!=size or h.hexdigest()!=digest:raise ValueError('Model SHA-256 doğrulaması başarısız.')
                os.replace(temp,dst);print('Model doğrulandı:',name);break
            except Exception as e:
                print('İndirme başarısız:',e)
                try:temp.unlink(missing_ok=True)
                except OSError:pass
        else:raise RuntimeError('Model indirilemedi; bağlantıyı kontrol edin.')
if __name__=='__main__':
    try:install();print('Yüz modelleri hazır.')
    except Exception as exc:print('HATA:',exc);sys.exit(1)
