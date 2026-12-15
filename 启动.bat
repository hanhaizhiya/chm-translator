@echo off
cd /d "%~dp0"
where pythonw >nul 2>nul
if not errorlevel 1 (
  start "" pythonw "启动CHM翻译助手.pyw"
  exit /b
)
where python >nul 2>nul
if not errorlevel 1 (
  start "" python "启动CHM翻译助手.pyw"
  exit /b
)
echo 未找到 Python，请先安装 Python 3.9+ 并勾选 Add to PATH。
pause
