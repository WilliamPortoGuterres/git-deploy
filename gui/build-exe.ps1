# Gera os executáveis da GUI com PyInstaller.
#
#   .\gui\build-exe.ps1              # gera a GUI moderna (recomendada)
#   .\gui\build-exe.ps1 -Classic     # gera também a GUI clássica (Tkinter puro)
#
# Saída: gui\dist\git-deploy-gui.exe  (e git-deploy-gui-classic.exe com -Classic)
# Requer: pip install pyinstaller customtkinter
param([switch]$Classic)

$ErrorActionPreference = "Stop"
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
Push-Location $here
try {
    python -m pip install --quiet --upgrade pyinstaller -r requirements.txt

    Write-Host "==> Build GUI moderna (git-deploy-gui.exe)..." -ForegroundColor Cyan
    python -m PyInstaller --noconfirm --clean git-deploy-gui.spec

    if ($Classic) {
        Write-Host "==> Build GUI clássica (git-deploy-gui-classic.exe)..." -ForegroundColor Cyan
        python -m PyInstaller --noconfirm --clean git-deploy-gui-classic.spec
    }

    Write-Host "`nPronto. Executáveis em: $here\dist" -ForegroundColor Green
    Write-Host "Os perfis serão gravados em 'profiles\' ao lado do .exe (persistem entre execuções)." -ForegroundColor Yellow
}
finally {
    Pop-Location
}
