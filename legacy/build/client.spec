# Archived obsolete build target.
# -*- mode: python ; coding: utf-8 -*-
from PyInstaller.utils.hooks import collect_submodules

hiddenimports = (
    collect_submodules('win32timezone')
    + collect_submodules('pystray')
    + collect_submodules('webview')
)
a = Analysis(
    ['../agent/application.py'],
    pathex=['..'],
    binaries=[],
    datas=[],
    hiddenimports=hiddenimports,
)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, a.binaries, a.datas, [], name='1CSessionControlClient', console=False)
