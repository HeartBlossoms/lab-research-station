# 实验室洗玻璃轮班 — PowerShell 启动脚本
$ErrorActionPreference = "Stop"
Set-Location -Path $PSScriptRoot

Write-Host "========================================"
Write-Host "  实验室洗玻璃轮班"
Write-Host "========================================"

$py = $null
if (Get-Command python -ErrorAction SilentlyContinue) { $py = "python" }
elseif (Get-Command py -ErrorAction SilentlyContinue) { $py = "py" }
if (-not $py) {
    Write-Error "未找到 Python，请先安装 Python 3.10+ 并加入 PATH。"
}

if (-not (Test-Path ".venv\Scripts\python.exe")) {
    Write-Host "[1/3] 创建虚拟环境..."
    if ($py -eq "py") { & py -3 -m venv .venv } else { & python -m venv .venv }
}

Write-Host "[2/3] 安装依赖..."
& ".venv\Scripts\python.exe" -m pip install -r requirements.txt -q

Write-Host "[3/3] 启动服务 http://0.0.0.0:8080 ..."
Write-Host "本机: http://127.0.0.1:8080"
Write-Host "校内: http://<主机校内IP>:8080  （ipconfig 查看 IPv4）"
Write-Host "演示账号: a-g / demo123 （a 为管理员）"
& ".venv\Scripts\python.exe" app.py
