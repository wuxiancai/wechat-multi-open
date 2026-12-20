@echo off
chcp 65001 >nul
cd /d "%~dp0"
where py >nul 2>nul
if %errorlevel%==0 (
  py -3 -c "import sys; raise SystemExit(0 if sys.version_info >= (3,10) else 1)"
  if not errorlevel 1 (
    py -3 app.py
    exit /b %errorlevel%
  )
)
where python >nul 2>nul
if %errorlevel%==0 (
  python -c "import sys; raise SystemExit(0 if sys.version_info >= (3,10) else 1)"
  if not errorlevel 1 (
    python app.py
    exit /b %errorlevel%
  )
)
echo 需要安装 Python 3.10 或更高版本后再运行。
echo 下载地址：https://www.python.org/downloads/windows/
pause
