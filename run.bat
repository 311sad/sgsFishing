@echo off
chcp 65001 >nul
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo [首次运行] 未找到 .venv 虚拟环境，正在尝试自动创建并安装依赖...
    where python >nul 2>&1
    if errorlevel 1 (
        echo [错误] 未检测到 Python，请先安装 Python 3.10+ 或直接下载 GitHub Releases 成品压缩包。
        pause
        exit /b 1
    )
    python -m venv .venv
    if errorlevel 1 (
        echo [错误] 创建 .venv 虚拟环境失败。
        pause
        exit /b 1
    )
    ".venv\Scripts\python.exe" -m pip install -r requirements.txt
    if errorlevel 1 (
        echo [错误] 安装依赖失败，请检查网络连接后重试。
        pause
        exit /b 1
    )
)

".venv\Scripts\python.exe" main.py %*
if errorlevel 1 pause
