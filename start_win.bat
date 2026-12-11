@echo off
chcp 65001 >nul
REM 野猫拼字台（NekoType）Windows 一键启动脚本 — 咲良田的野猫汉化组制作
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
  where py >nul 2>nul
  if %errorlevel%==0 (
    set "PY_CMD=py -3"
  ) else (
    where python >nul 2>nul
    if %errorlevel%==0 (
      set "PY_CMD=python"
    ) else (
      echo 未找到 Python 3（建议 3.11~3.13）。请先安装 Python 或直接从 GitHub Releases 下载 Windows 免装版。
      pause
      exit /b 1
    )
  )
  echo [NekoType] 首次运行：正在创建虚拟环境并安装核心依赖...
  %PY_CMD% -m venv .venv
  if errorlevel 1 (
    pause
    exit /b 1
  )
  .venv\Scripts\python.exe -m pip install --upgrade pip --quiet
  .venv\Scripts\python.exe -m pip install -r requirements.txt
  if errorlevel 1 (
    pause
    exit /b 1
  )
)

start "" /b .venv\Scripts\pythonw.exe -m nekotype %*
if errorlevel 1 (
  .venv\Scripts\python.exe -m nekotype %*
  pause
)
