# -*- mode: python ; coding: utf-8 -*-
# PyInstaller spec da GUI CLÁSSICA (git_deploy_gui.py, Tkinter puro).
#
#   Gera dist/git-deploy-gui-classic.exe (onefile, sem console).
#   Sem dependências externas de Python; embute apenas os hooks bash.
#   profiles/ fica gravável ao lado do .exe (não embutido).
#
# Build:  pyinstaller gui/git-deploy-gui-classic.spec

datas = [
    ("../bin/post-receive", "bin"),
    ("../bin/rollback.sh", "bin"),
]

a = Analysis(
    ["git_deploy_gui.py"],
    pathex=["."],
    binaries=[],
    datas=datas,
    hiddenimports=[],
    hookspath=[],
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="git-deploy-gui-classic",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
)
