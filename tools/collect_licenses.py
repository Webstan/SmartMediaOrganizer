"""Collect installed dependency notices for the Windows portable distribution."""
from importlib.metadata import distributions
from pathlib import Path
import shutil
import re
import sys

out=Path('third_party_licenses')
out.mkdir(exist_ok=True)
for dist in distributions():
    name=dist.metadata.get('Name','unknown')
    folder=out / re.sub(r'[^A-Za-z0-9_.-]', '_', name)
    for file in dist.files or ():
        base=file.name.lower()
        if not any(key in base for key in ('license','licence','copying','notice','copyright')):
            continue
        src=Path(dist.locate_file(file))
        if src.is_file():
            safe_parts=[re.sub(r'[^A-Za-z0-9_.-]', '_', part) for part in file.parts if part not in ('.','..','/','\\')]
            dest=folder.joinpath(*safe_parts)
            dest.parent.mkdir(parents=True,exist_ok=True)
            shutil.copy2(src,dest)
prefix=Path(sys.base_prefix)
for file in [prefix/'LICENSE.txt',prefix/'LICENSE',*prefix.glob('tcl/**/license.terms')]:
    if file.is_file():
        dest=out/'python-tcl-tk'/file.relative_to(prefix)
        dest.parent.mkdir(parents=True,exist_ok=True)
        shutil.copy2(file,dest)
(out/'README.txt').write_text('Dependency and runtime notices collected from the Windows build environment. '
    'The Smart Media Organizer source is MIT licensed; bundled third-party software retains its upstream licenses. '
    'Face model files are downloaded separately and are not bundled.\n',encoding='utf-8')
print('Collected',sum(p.is_file() for p in out.rglob('*')),'notice files.')
