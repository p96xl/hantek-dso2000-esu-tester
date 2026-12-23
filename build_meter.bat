@echo off
setlocal
REM Build dist\esu_meter.exe (Hantek 6022BE ESU Meter). Run on Windows; needs Python once, here only.
REM Target PCs need nothing but the one-time Zadig driver step in README-ESU-Meter.txt.
REM Library pinned to a commit (no PyPI release; the git tags are years old). Bump deliberately.
set LIB=https://github.com/Ho-Ro/Hantek6022API/archive/cf6a1032f1064397b98da6f297f7ba6f71b5fb78.zip

python -m pip install numpy libusb1 PySide6 pyinstaller "%LIB%"
if errorlevel 1 (
    echo.
    echo FAILED: pip install did not complete.
    exit /b 1
)

python esu_meter.py --selftest
if errorlevel 1 (
    echo.
    echo FAILED: selftest.
    exit /b 1
)

if exist "dist\esu_meter.exe" del /q "dist\esu_meter.exe"

REM collect-all PyHT6022 = the firmware .ihex files; usb1 = the bundled libusb-1.0.dll
python -m PyInstaller --noconfirm --clean --onefile --windowed --name esu_meter ^
  --collect-all PyHT6022 --collect-all usb1 esu_meter.py
if errorlevel 1 (
    echo.
    echo FAILED: PyInstaller.
    exit /b 1
)
if not exist "dist\esu_meter.exe" (
    echo.
    echo FAILED: no dist\esu_meter.exe produced.
    exit /b 1
)
echo.
echo Built dist\esu_meter.exe
