# -*- coding: utf-8 -*-
"""Download only the verified official OpenCV models, never user images."""
import hashlib
import os
import sys
import uuid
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
def install(progress=print,cancel=None):
    def check_cancel():
        if cancel is not None and cancel.is_set():
            raise InterruptedError('Model kurulumu durduruldu.')
    MODEL_DIR.mkdir(parents=True,exist_ok=True)
    for folder,name,size,digest in MODELS:
        check_cancel()
        dst=MODEL_DIR/name
        if verify(dst,size,digest):progress(f'{name} doğrulandı.');continue
        temp=dst.with_name(f'{name}.{uuid.uuid4().hex}.part')
        urls=[
            f'https://media.githubusercontent.com/media/opencv/opencv_zoo/main/models/{folder}/{name}',
            f'https://huggingface.co/opencv/opencv_zoo/resolve/main/models/{folder}/{name}',
        ]
        for url in urls:
            try:
                check_cancel()
                progress(f'İndiriliyor: {name}')
                n=0;h=hashlib.sha256()
                with urllib.request.urlopen(urllib.request.Request(url,headers={'User-Agent':'SmartMediaOrganizer/0.7'}),timeout=60) as response, open(temp,'wb') as f:
                    while True:
                        check_cancel()
                        b=response.read(1024*1024)
                        if not b:break
                        n+=len(b)
                        if n>size:raise ValueError('Model beklenenden büyük.')
                        f.write(b);h.update(b)
                if n!=size or h.hexdigest()!=digest:raise ValueError('Model SHA-256 doğrulaması başarısız.')
                check_cancel()
                os.replace(temp,dst);progress(f'Model doğrulandı: {name}');break
            except Exception as e:
                try:temp.unlink(missing_ok=True)
                except OSError:pass
                if isinstance(e,InterruptedError):raise
                progress(f'İndirme başarısız: {e}')
        else:raise RuntimeError('Model indirilemedi; bağlantıyı kontrol edin.')
if __name__=='__main__':
    try:install();print('Yüz modelleri hazır.')
    except Exception as exc:print('HATA:',exc);sys.exit(1)
