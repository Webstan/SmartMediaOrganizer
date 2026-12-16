"""Test source and frozen routing without opening user files or windows."""
from pathlib import Path
import sys
from unittest.mock import patch
import SmartMediaOrganizer as smo
import PortableLauncher as launcher


def tests():
    scripts = {'flatten':'Duzlestir.py','separate':'Duzlestir.py','video':'VideoKopya.py','photo':'FotoBenzer.py','faces':'YuzKisiler.py'}
    for tool,script in scripts.items():
        with patch.object(sys,'frozen',False,create=True):
            cmd=smo.tool_command(tool)
            assert Path(cmd[1]).name==script
            assert ('--ayir' in cmd)==(tool=='separate')
        with patch.object(sys,'frozen',True,create=True), patch.object(smo.subprocess,'Popen') as popen:
            assert smo.tool_command(tool)==[sys.executable,'--tool',tool]
            smo.launch_tool(tool)
            assert popen.call_args.kwargs['env']['PYINSTALLER_RESET_ENVIRONMENT']=='1'
    for tool,module,args in [
        ('main','SmartMediaOrganizer',{}),('flatten','Duzlestir',{'separate':False}),
        ('separate','Duzlestir',{'separate':True}),('video','VideoKopya',{}),
        ('photo','FotoBenzer',{}),('faces','YuzKisiler',{})]:
        with patch(f'{module}.launch') as fn:
            launcher.dispatch(tool)
            fn.assert_called_once_with(**args)
    print('PASS: portable source/frozen routes and independent child runtime.')

if __name__=='__main__':
    tests()
