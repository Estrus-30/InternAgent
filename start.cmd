@echo off
setlocal
cd /d "%~dp0"
set PYTHONUTF8=1
if exist ".venv\Scripts\pythonw.exe" (
  start "" ".venv\Scripts\pythonw.exe" "%~dp0desktop_launcher.py"
  exit /b
)
for /f "delims=" %%P in ('where.exe pythonw.exe 2^>nul ^| findstr.exe /i /v WindowsApps') do (
  start "" "%%P" "%~dp0desktop_launcher.py"
  exit /b
)
where.exe pyw.exe >nul 2>&1
if not errorlevel 1 (
  start "" pyw.exe -3 "%~dp0desktop_launcher.py"
  exit /b
)
powershell.exe -NoProfile -Command "Add-Type -AssemblyName System.Windows.Forms; [void][System.Windows.Forms.MessageBox]::Show('Please install Python 3.12 with Tcl/Tk and Add Python to PATH, then reopen start.cmd.', 'InternAgent')"
