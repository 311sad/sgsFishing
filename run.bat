@echo off
chcp 65001 >nul
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo [错误] 未找到 .venv 虚拟环境，请先安装依赖。
    pause
    exit /b 1
)
".venv\Scripts\python.exe" main.py %*
