# -*- mode: python ; coding: utf-8 -*-
import site
from pathlib import Path

from PyInstaller.utils.hooks import collect_submodules

project_root = Path(SPECPATH).resolve().parent
pywin32_site_packages = project_root / '.build-venv' / 'Lib' / 'site-packages'
if pywin32_site_packages.is_dir():
    # PyInstaller may run with PYTHONPATH, which does not process pywin32's .pth file.
    site.addsitedir(str(pywin32_site_packages))

hiddenimports = (
    collect_submodules('uvicorn')
    + collect_submodules('win32timezone')
    + collect_submodules('webview')
    + ['win32serviceutil', 'win32service', 'win32event', 'servicemanager', 'pywintypes']
)
a = Analysis(
    ['../control_center/application.py'],
    pathex=['..'],
    binaries=[],
    datas=[
        ('../control_center/ui/templates', 'control_center/ui/templates'),
        ('../shared/ui/templates', 'shared/ui/templates'),
        ('../shared/ui/static', 'shared/ui/static'),
        ('../control_center/config.example.toml', 'control_center'),
    ],
    hiddenimports=hiddenimports,
)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, a.binaries, a.datas, [], name='1CSessionControlCenter', console=False)
