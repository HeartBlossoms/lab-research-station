@echo off
chcp 65001 >nul
cd /d "%~dp0"

echo ========================================
echo   实验室科研服务站
echo ========================================
echo.

set "PY="
where python >nul 2>nul && set "PY=python"
if not defined PY (
  where py >nul 2>nul && set "PY=py -3"
)
if not defined PY (
  echo [错误] 未找到 Python。请安装 Python 3.10+ 并勾选 Add to PATH。
  pause
  exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
  echo [1/3] 创建虚拟环境...
  %PY% -m venv .venv
  if errorlevel 1 (
    echo [错误] 创建虚拟环境失败。
    pause
    exit /b 1
  )
)

echo [2/3] 安装依赖...
".venv\Scripts\python.exe" -m pip install -r requirements.txt -q
if errorlevel 1 (
  echo [错误] 依赖安装失败。
  pause
  exit /b 1
)

echo [3/3] 启动服务...
echo.
echo 本机访问:   http://127.0.0.1:8080
echo 校内网访问: http://^<本机校内IP^>:8080
echo 查看校内 IP 可运行: ipconfig
echo 演示账号: a-g / demo123 （a 为管理员）
echo 按 Ctrl+C 可停止服务。
echo.

".venv\Scripts\python.exe" app.py
pause
