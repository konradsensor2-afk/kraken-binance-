@echo off
chcp 65001 >nul
set "DIR=%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -Command "$s=(New-Object -ComObject WScript.Shell).CreateShortcut([Environment]::GetFolderPath('Desktop')+'\NORSOK.lnk'); $s.TargetPath='pyw.exe'; $s.Arguments='\"%DIR%notrk_demo_24_7_rozbudowany.py\"'; $s.WorkingDirectory='%DIR%'; $s.IconLocation='%DIR%norsok.ico'; $s.Save()"
echo Skrot NORSOK z ikona zostal dodany na pulpit.
pause
