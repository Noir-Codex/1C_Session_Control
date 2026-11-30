# Archived obsolete build target.
# -*- mode: python ; coding: utf-8 -*-
a = Analysis(
    ['../agent/main.py'],
    pathex=['..'],
    binaries=[],
    datas=[],
    hiddenimports=['psutil'],
)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, a.binaries, a.datas, [], name='1CSessionControlAgent', console=True)
