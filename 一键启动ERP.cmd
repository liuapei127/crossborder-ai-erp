@echo off
setlocal
chcp 65001 >nul
title Aether ERP
cd /d "%~dp0" || exit /b 1
if not exist "backend\.venv\Scripts\python.exe" (
    echo [ERP] 正在准备 Python 环境...
    uv sync --directory backend --frozen --extra dev --extra milvus || goto failed
)
"backend\.venv\Scripts\python.exe" -X utf8 "scripts\start_erp.py" %*
if errorlevel 1 goto failed
exit /b 0

:failed
echo [ERP] 启动未完成，请查看上方提示。
if /i not "%~1"=="--no-open" pause
exit /b 1
