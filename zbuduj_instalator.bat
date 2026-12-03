@echo off
chcp 65001 >nul
rem Budowanie NORSOK.exe i instalatora na wlasnym komputerze z Windows.
cd /d "%~dp0"
py -m pip install --upgrade pip
py -m pip install pyinstaller || goto :blad
py -m PyInstaller --noconfirm --clean --windowed --name NORSOK --icon norsok.ico --add-data "norsok.ico;." --add-data "norsok.png;." --add-data "norsok_48.png;." notrk_demo_24_7_rozbudowany.py || goto :blad
echo.
echo Program gotowy: dist\NORSOK\NORSOK.exe
set "ISCC=%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe"
if exist "%ISCC%" (
  "%ISCC%" installer\norsok.iss || goto :blad
  echo Instalator gotowy w folderze installer\Output
) else (
  echo Brak Inno Setup 6 - zainstaluj go z jrsoftware.org, aby zrobic tez instalator.
)
pause
exit /b 0
:blad
echo BLAD budowania.
pause
exit /b 1
