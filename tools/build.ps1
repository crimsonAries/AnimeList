# One-click build for AnimeList v4.7 (Windows / PowerShell)
# Usage: powershell -ExecutionPolicy Bypass -File .\tools\build.ps1
# Output: dist\AnimeList_v4.exe and root AnimeList_v4.exe

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

$py = Join-Path $root '.venv\Scripts\python.exe'
if (-not (Test-Path $py)) {
    throw "Virtual environment .venv not found. Run: python -m venv .venv"
}

& $py -m pip install -r requirements/dev.txt
if ($LASTEXITCODE -ne 0) { throw "Dependency installation failed" }

& $py -m PyInstaller --clean --noconfirm --onefile --noconsole `
    --name AnimeList_v4 `
    --icon bgm.ico `
    --add-data "index.html;." `
    --exclude-module PyQt6 --exclude-module PyQt5 --exclude-module PySide2 --exclude-module PySide6 --exclude-module qtpy `
    --exclude-module setuptools --exclude-module pkg_resources --exclude-module distutils `
    --exclude-module pythonwin --exclude-module win32ui --exclude-module win32com --exclude-module pywin --exclude-module win32 --exclude-module pywintypes `
    --exclude-module ujson --exclude-module mypyc --exclude-module tkinter --exclude-module idlelib `
    main.py
if ($LASTEXITCODE -ne 0) { throw "Build failed" }

Copy-Item (Join-Path $root 'dist\AnimeList_v4.exe') (Join-Path $root 'AnimeList_v4.exe') -Force

Write-Host ""
Write-Host "Build complete: $root\dist\AnimeList_v4.exe"
Write-Host "Copied to: $root\AnimeList_v4.exe"
Write-Host "Note: copy the date folder next to the exe when running from a new directory."

exit 0
