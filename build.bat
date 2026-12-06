@echo off
REM Builds a single MSFSViewTuner.exe that asks for administrator rights when started.
cd /d "%~dp0"
python -m pip install --upgrade pyinstaller || goto :eof
python -m PyInstaller --noconfirm --onefile --windowed --uac-admin --name MSFSViewTuner --icon msfs_view_tuner\assets\icon.ico --add-data "msfs_view_tuner\assets;msfs_view_tuner\assets" launcher.py
echo.
echo Built: dist\MSFSViewTuner.exe
pause
