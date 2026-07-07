@echo off
rem Roda a suite de testes do git-deploy.
setlocal
set DIR=%~dp0
python "%DIR%test_core.py"
