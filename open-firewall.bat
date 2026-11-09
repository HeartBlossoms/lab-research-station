@echo off
chcp 65001 >nul
echo 将请求管理员权限，放行 TCP 8080 端口，让同一校园网的手机/电脑能打开网站。
echo.
powershell -Command "Start-Process powershell -Verb RunAs -ArgumentList '-NoProfile -Command \"netsh advfirewall firewall delete rule name=实验室洗玻璃轮班8080 >$null 2>&1; netsh advfirewall firewall add rule name=实验室洗玻璃轮班8080 dir=in action=allow protocol=TCP localport=8080; if ($LASTEXITCODE -eq 0) { Write-Host OK: 已放行 8080; pause } else { Write-Host FAIL; pause }\"'"
