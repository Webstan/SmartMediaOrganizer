# -*- coding: utf-8 -*-
"""Single Windows executable entry point; source execution also supported."""
import argparse
import json
import sys
import traceback
from pathlib import Path

TOOLS = ('main', 'flatten', 'separate', 'video', 'photo', 'faces')


def dispatch(tool):
    # Explicit, lazy imports let PyInstaller find each module and its libraries.
    if tool == 'main':
        from SmartMediaOrganizer import launch
        return launch()
    if tool in ('flatten', 'separate'):
        from Duzlestir import launch
        return launch(separate=tool == 'separate')
    if tool == 'video':
        from VideoKopya import launch
        return launch()
    if tool == 'photo':
        from FotoBenzer import launch
        return launch()
    if tool == 'faces':
        from YuzKisiler import launch
        return launch()
    raise ValueError(f'Unknown tool: {tool}')


def smoke_test(report):
    """Test the bundled runtime, image/OpenCV libraries, and all six GUI routes.

    CI runs this in isolated temporary application data. No archive is scanned.
    """
    result = {'ok': False, 'windows': [], 'version': None}
    try:
        import tkinter as tk
        from tkinter import messagebox
        from unittest.mock import patch
        from PIL import Image, ImageTk
        import cv2
        import numpy as np
        from SmartMediaOrganizer import VERSION, connect
        import tempfile
        result['version'] = VERSION
        assert hasattr(cv2, 'FaceDetectorYN') and hasattr(cv2, 'FaceRecognizerSF')
        image = Image.new('RGB', (32, 32), 'red')
        gray = cv2.cvtColor(np.asarray(image), cv2.COLOR_RGB2GRAY)
        assert gray.shape == (32, 32)
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / 'test.sqlite3'
            with connect(db_path) as db:
                assert db.execute('SELECT 1').fetchone()[0] == 1
            db_path.unlink()

        # Construct the actual application windows without performing operations.
        # Intercept mainloop only to inspect the widgets and close immediately.
        original_loop = tk.Tk.mainloop
        original_tk = tk.Tk
        opened = []
        def inspect(self, *args, **kwargs):
            self.update_idletasks()
            assert self.winfo_children(), 'No GUI widgets'
            # Exercise Pillow's bundled Tk extension.
            preview = ImageTk.PhotoImage(image, master=self)
            assert preview.width() == 32
            del preview
            opened.append(self.title())
            self.destroy()
        tk.Tk.mainloop = inspect
        try:
            for tool in TOOLS:
                prior = len(opened)
                with patch.object(messagebox,'showerror',side_effect=RuntimeError(f'GUI error: {tool}')), patch.object(messagebox,'showinfo',side_effect=RuntimeError(f'Unexpected GUI dialog: {tool}')):
                    dispatch(tool)
                assert len(opened) == prior + 1, f'GUI did not open: {tool}'
                result['windows'].append(tool)
        finally:
            original_tk.mainloop = original_loop
        result['ok'] = True
        result['opencv'] = cv2.__version__
    except Exception:
        result['error'] = traceback.format_exc()
    Path(report).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    return 0 if result['ok'] else 1


def main(argv=None):
    parser = argparse.ArgumentParser(description='Smart Media Organizer')
    parser.add_argument('--tool', choices=TOOLS, default='main')
    parser.add_argument('--smoke-test', metavar='REPORT')
    args = parser.parse_args(argv)
    if args.smoke_test:
        return smoke_test(args.smoke_test)
    try:
        dispatch(args.tool)
        return 0
    except Exception as exc:
        # Windowed builds have no console, so provide a visible startup error.
        import tkinter as tk
        from tkinter import messagebox
        root = tk.Tk()
        root.withdraw()
        messagebox.showerror('Smart Media Organizer', f'Uygulama açılamadı:\n{exc}', parent=root)
        root.destroy()
        return 1


if __name__ == '__main__':
    sys.exit(main())
