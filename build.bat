@echo off
REM Builds a single MSFSViewTuner.exe that asks for administrator rights when started.
cd /d "%~dp0"
python -m pip install --upgrade pyinstaller || goto :eof
python -m PyInstaller --noconfirm --onefile --windowed --uac-admin --name MSFSViewTuner launcher.py
echo.
echo Built: dist\MSFSViewTuner.exe
pause
