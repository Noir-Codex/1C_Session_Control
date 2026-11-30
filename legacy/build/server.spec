# Archived obsolete build target.
# -*- mode: python ; coding: utf-8 -*-
from PyInstaller.utils.hooks import collect_submodules

hiddenimports = (
    collect_submodules('uvicorn')
    + collect_submodules('win32timezone')
    + collect_submodules('webview')
    + ['app']
)
a = Analysis(
    ['../server/application.py'],
    pathex=['..'],
    binaries=[],
    datas=[('../web/templates', 'web/templates'), ('../web/static', 'web/static'), ('../config.example.toml', '.')],
    hiddenimports=hiddenimports,
)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, a.binaries, a.datas, [], name='1CSessionControlServer', console=False)
