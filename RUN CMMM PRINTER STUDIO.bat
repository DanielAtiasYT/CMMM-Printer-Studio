@echo off
setlocal
cd /d "%~dp0"

set "PYTHONPATH=%~dp0src;%PYTHONPATH%"

if exist "%~dp0.venv\Scripts\pythonw.exe" (
    start "" "%~dp0.venv\Scripts\pythonw.exe" -m cmmm_printer_studio
    exit /b 0
)

where pythonw.exe >nul 2>nul
if not errorlevel 1 (
    start "" pythonw.exe -m cmmm_printer_studio
    exit /b 0
)

where pyw.exe >nul 2>nul
if not errorlevel 1 (
    start "" pyw.exe -3 -m cmmm_printer_studio
    exit /b 0
)

echo CMMM Printer Studio requires Python 3.11 or newer with Tkinter.
echo.
echo Install Python, then run this launcher again.
echo.
pause
exit /b 1
