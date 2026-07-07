@echo off
rem Abre a interface grafica do git-deploy sem mostrar janela de console.
setlocal
set DIR=%~dp0
where pythonw >nul 2>nul
if %ERRORLEVEL%==0 (
    start "" pythonw "%DIR%git_deploy_gui.py"
) else (
    start "" python "%DIR%git_deploy_gui.py"
)
