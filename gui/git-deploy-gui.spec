# -*- mode: python ; coding: utf-8 -*-
# PyInstaller spec da GUI MODERNA (app.py, CustomTkinter).
#
#   Gera dist/git-deploy-gui.exe (onefile, sem console).
#   - bin/post-receive, bin/rollback.sh, bin/deploy-now.sh e templates/ vão
#     EMBUTIDOS (read-only),
#     lidos em runtime de sys._MEIPASS (ver core._resource_base()).
#   - profiles/ NÃO é embutido: fica gravável ao lado do .exe (core._data_base()).
#
# Build:  pyinstaller gui/git-deploy-gui.spec
from PyInstaller.utils.hooks import collect_all

# customtkinter carrega temas/JSON em runtime -> precisa dos data files.
ctk_datas, ctk_binaries, ctk_hidden = collect_all("customtkinter")

datas = ctk_datas + [
    ("../bin/post-receive", "bin"),
    ("../bin/rollback.sh", "bin"),
    ("../bin/deploy-now.sh", "bin"),
    ("../bin/deploy-incremental.sh", "bin"),
    ("../templates", "templates"),
]

a = Analysis(
    ["app.py"],
    pathex=["."],
    binaries=ctk_binaries,
    datas=datas,
    hiddenimports=ctk_hidden,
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
    name="git-deploy-gui",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    runtime_tmpdir=None,
    console=False,          # GUI: sem janela de console
    disable_windowed_traceback=False,
    argv_emulation=False,
)
