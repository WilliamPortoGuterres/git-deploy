@echo off
rem Abre a interface grafica moderna do git-deploy (CustomTkinter), sem console.
setlocal
set DIR=%~dp0

rem garante que o customtkinter esteja instalado
python -c "import customtkinter" 1>nul 2>nul
if errorlevel 1 (
    echo Instalando dependencia customtkinter...
    python -m pip install customtkinter
)

where pythonw >nul 2>nul
if %ERRORLEVEL%==0 (
    start "" pythonw "%DIR%app.py"
) else (
    start "" python "%DIR%app.py"
)
