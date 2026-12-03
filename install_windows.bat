@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo Sprawdzam Pythona...
py -c "import sys, tkinter; print('Python', sys.version.split()[0], '(64-bit)' if sys.maxsize > 2**32 else '(32-bit)')" || goto :brak
echo.
echo NORSOK nie wymaga dodatkowych bibliotek - wszystko gotowe.
echo Uruchom start.bat
pause
exit /b 0
:brak
echo.
echo  Nie znaleziono Pythona z modulem tkinter.
echo  Zainstaluj Pythona z python.org (dowolna wersja 3.10+, 32 lub 64-bit)
echo  i zaznacz przy instalacji "tcl/tk and IDLE" oraz "Add python.exe to PATH".
pause
exit /b 1
