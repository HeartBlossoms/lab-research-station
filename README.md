# 实验室科研服务站

校内网中文轮班网站：7 人、每班 2 人、每轮 7 班、预排 14 轮。  
**免登录**，打开网页即可用；撤销 / 恢复默认班表需要管理员密码 `admin`。

本仓库同时支持：

1. **Windows 实验室电脑**本地运行（开发/备份）
2. **鲁班猫 3588 开发板**常驻服务（推荐生产入口，开机自启）

本地电脑上的工程**不要删**；板子是另一份部署，可用脚本重新同步。

---

## 当前访问入口

| 角色 | 地址 |
|------|------|
| 推荐（3588 开发板，开机自启） | http://10.51.6.100:8080/ |
| Windows 本机调试 | http://127.0.0.1:8080/ |
| Windows 当主机时的校内访问 | http://\<电脑以太网IPv4\>:8080/ |

板卡 SSH（仅机主维护用）：

```bash
ssh root@10.51.6.100
# 密码为板卡默认 root 密码（见机主私密记录，勿提交到公开文档）
```

---

## 默认班表事实

- 已洗：吴劲锐 · 王鹏超（2026-11-06）
- 已洗：韩旭 · 卢新福（2026-11-09）
- 当前待洗：崔颖璇 · 申亚杰
- 后续排班尽量拆开：刘渝凡 / 吴劲锐

一键恢复默认班表时：**已点「完成本次」的班次保留**，只重置后面未洗班次。

---

## A. Windows 电脑怎么跑

1. 安装 Python 3.10+（勾选 Add to PATH）
2. 进入本目录，双击 `start.bat`（或 `.\start.ps1`）
3. 保持黑色窗口不关
4. 浏览器打开 http://127.0.0.1:8080/

同学访问电脑时：

1. 电脑与手机同一校园网
2. 本机 `ipconfig` 查以太网 IPv4
3. 访问 `http://<IPv4>:8080/`
4. 若不通：右键管理员运行 `open-firewall.bat`

详细操作见 `使用说明.md`。

---

## B. 鲁班猫 3588 怎么部署（已做过一次）

板卡环境：Debian 11 / aarch64 / Python 3.9 / systemd。  
板卡**常无外网**，因此依赖用本机下载好的 `wheels_aarch64/` 离线安装。

### 一键部署（在 Windows 工程目录）

```bat
.\.venv\Scripts\python.exe -m pip download Flask==3.0.3 Werkzeug==3.0.3 importlib-metadata zipp -d wheels_aarch64 --platform manylinux2014_aarch64 --python-version 39 --only-binary=:all:
set LAB_BOARD_PASS=你的板卡root密码
.\.venv\Scripts\python.exe scripts\deploy_to_3588.py
```

部署结果：

- 代码目录：`/opt/lab-glass-duty`
- 依赖目录：`/opt/lab-glass-duty/vendor`
- systemd 服务：`lab-glass-duty.service`（已 enable，开机自启）
- 监听：`0.0.0.0:8080`

### 板卡常用命令

```bash
systemctl status lab-glass-duty
systemctl restart lab-glass-duty
systemctl stop lab-glass-duty
journalctl -u lab-glass-duty -f
```

### 开机自启原理

`systemd` 在 `multi-user.target` 启动时拉起服务：

```text
/etc/systemd/system/lab-glass-duty.service
  → /usr/bin/python3 /opt/lab-glass-duty/app.py
  → PYTHONPATH=/opt/lab-glass-duty/vendor
```

掉线会自动 `Restart=always`。

---

## 背后逻辑（给机主看）

### 1. 你本地到底在跑什么？

不是“网上租的服务器”，而是一台**常开的内网机器**上跑的 Python 程序：

```text
浏览器  --HTTP-->  Flask(app.py:8080)  --读写-->  SQLite(data/schedule.db)
```

- `app.py`：网页路由（首页/班表/调班/历史/设置/API）
- `schedule_logic.py`：排班、完成、单人调班
- `history_log.py`：操作历史、撤销、恢复默认（保留已洗事实）
- `templates/` + `static/`：手机优先前端
- `data/schedule.db`：全员共享的同一份数据

七人打开同一地址，读的是**同一份数据库**，所以班表一致。

### 2. 内网 IP 是怎么来的？

开发板网口 `eth0` 接到实验室/校园网交换机后，一般由**校园网 DHCP**分配 IPv4（当前是 `10.51.6.100/23`）。  
也可以在板卡网络配置里写成静态 IP。  
`10.51.6.x` 是私网地址，外网访问不到；只有同一校园网可达的设备能打开。

Flask 监听 `0.0.0.0:8080` 的意思是：网卡上所有地址的 8080 都接请求，所以别人用 `http://10.51.6.100:8080` 能进。

### 3. 一整套访问流程

```text
1) 3588 开机
2) systemd 自动启动 lab-glass-duty
3) 程序绑定 0.0.0.0:8080，读写 /opt/lab-glass-duty/data/schedule.db
4) 同学手机连校园网
5) 浏览器访问 http://10.51.6.100:8080
6) 点「完成本次」→ POST /api/complete → 写库 → 其他人刷新看到更新
```

Windows 电脑方案同理，只是主机换成电脑 IP，启动方式换成 `start.bat`。

### 4. 业务规则摘要

- 一轮 7 班，模板：`A+B → C+D → E+F → G+A → B+C → D+E → F+G`
- 每人每轮恰好 2 班；相邻班不重人
- 调班：只调当前最近班，单人对调，搭档继续
- 完成：幂等，并发只记一次
- 撤销 / 恢复默认：要管理员密码 `admin`
- 恢复默认：保留已完成班次，只重置后面未洗部分

---

## 目录结构

```text
lab-glass-duty/
  app.py                 # Flask 入口
  config.py              # 端口、名单、默认完成事实
  db.py / schedule_logic.py / history_log.py
  templates/ static/
  data/schedule.db       # 运行后生成（勿随意删生产库）
  wheels_aarch64/        # 3588 离线依赖轮子（本地生成，不进 Git）
  scripts/deploy_to_3588.py
  start.bat / start.ps1  # Windows 启动
  使用说明.md             # 面向实验室同学的短说明
```

---

## 备份

- Windows：复制 `data/schedule.db`（最好先停服务）
- 3588：

```bash
systemctl stop lab-glass-duty
cp /opt/lab-glass-duty/data/schedule.db ~/schedule-backup-$(date +%F).db
systemctl start lab-glass-duty
```

---

## 重新同步代码到开发板

在 Windows 工程目录执行：

```bat
.\.venv\Scripts\python.exe scripts\deploy_to_3588.py
```

会覆盖板卡 `/opt/lab-glass-duty` 下的代码与依赖，并重启服务。数据库文件也会一并上传本地 `data/schedule.db`（注意：会覆盖板卡当前库；若只要更代码，先备份板卡库）。
