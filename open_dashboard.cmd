@echo off
pwsh -NoProfile -Command "Get-CimInstance Win32_Process | Where-Object { $_.Name -eq 'pythonw.exe' -and $_.CommandLine -match 'dashboard\.py' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }" >nul 2>&1
for /f "delims=" %%i in ('where pythonw 2^>nul') do (
    start "" "%%i" "%~dp0dashboard.py"
    exit /b 0
)
start "" python "%~dp0dashboard.py"
