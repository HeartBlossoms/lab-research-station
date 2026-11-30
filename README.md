# 实验室科研服务站

校内网免登录中文科研服务平台，整合**实验室值日排班**（洗玻璃 / 洗磁子）与 **CZTSSe 太阳电池实验流程**两大板块。  
全员打开同一地址即可使用；撤销操作与恢复默认班表需要管理员密码 `admin`。

GitHub 仓库：https://github.com/HeartBlossoms/lab-research-station

本仓库同时支持：

1. **鲁班猫 3588 开发板**常驻服务（推荐生产入口，开机自启）
2. **Windows 实验室电脑**本地运行（开发/调试/备份）

本地电脑上的工程**不要删**；板子是生产部署，可用脚本同步代码而不覆盖生产数据库。

---

## 网页主要内容

### 1. 首页站点目录（`/`）

打开网站首先看到「站点目录」，顶部主导航支持随时切换 **首页**、**实验室值日**、**实验流程**。

### 2. 实验室值日（`/duty`）

支持在顶部标签切换 **洗玻璃排班** 与 **洗磁子排班**，两套排班数据互不影响：

| 页面 | 路径 | 主要内容 |
|------|------|----------|
| 当前值日 | `/duty` | 展示本次待洗人员、上次已洗、下次轮到、本轮进度（每人 2 次）、累计完成次数，以及「完成本次」「撤销上一步」「申请调班」「填写搭档偏好」入口；页面下方附有标准清洗步骤 |
| 本轮班表 | `/duty/schedule` | 展示本轮全部 7 班安排（已完成灰显，当前待洗高亮）及全员实际完成次数 |
| 申请调班 | `/duty/swap` | 针对当前最近班进行单人调班，优先保证调班成功并尽量保留原搭档；洗玻璃支持连续上岗二次确认并重排后续轮次，洗磁子自动重排后续待洗班次 |
| 历史记录 | `/duty/history` | 全员可见的操作时间线（完成、调班、撤销、重置）、已生效调班前后对比、每班完成时间与确认人 |
| 搭档偏好 | `/duty/preferences` | 每位成员可选择 1–2 名希望合作的搭档或「都可以」，重新排班时优先考虑 |
| 设置 | `/duty/admin` | 修改成员显示姓名；输入管理员密码 `admin` 一键恢复默认班表（保留已完成班次） |

**内置清洗规程**：
- **洗玻璃步骤**：锡灯区分钠钙玻璃正反面 → 碱液手洗 → 60 ℃ 水浴超声清洗（碱液 → 去离子水 → 酒精 → 去离子水第 1 遍 → 去离子水第 2 遍，各 30 min）
- **洗磁子步骤**：酒精（第一遍 20 min）→ 丙酮（20 min）→ 酒精（第二遍 20 min）→ 去离子水（第一、二遍各 20 min）→ 刮磁子去污 → 去离子水（第三遍 20 min）→ 无尘布擦干

### 3. 实验流程（`/experiments`）

按器件制备顺序收录 **CZTSSe 太阳电池** 四步标准操作流程（可展开/折叠查看）：

1. **制备 CZTS 前驱体薄膜**（`/experiments/spin-coating`）
2. **制备 CZTSSe 吸收层**（`/experiments/selenization`）
3. **制备 CdS 缓冲层**（`/experiments/cds`）
4. **制备 i-ZnO/ITO 窗口层**（`/experiments/window-layer`）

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

- `app.py`：网页路由（首页目录 / 值日 / 班表 / 调班 / 历史 / 偏好 / 设置 / 实验流程 / API）
- `schedule_logic.py`：洗玻璃排班、完成、单人调班、后续轮重排
- `magnet_logic.py`：洗磁子排班、完成、调班与撤销
- `history_log.py`：操作历史、撤销、恢复默认（保留已洗事实）
- `templates/` + `static/`：手机优先前端（含 `templates/experiments/` 实验流程页面）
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

- 洗玻璃：7 人、每班 2 人、一轮 7 班，模板 `A+B → C+D → E+F → G+A → B+C → D+E → F+G`，库内预排 14 轮（页面仅展示本轮）
- 洗磁子：7 人、每班 2 人、单轮 7 班、每人恰好 2 次，独立维护
- 调班：只调当前最近班，优先保证调班成功，其次尽量保留原有搭档与避开搭档配置
- 完成：幂等，并发只记一次
- 撤销 / 恢复默认：需管理员密码 `admin`；恢复默认时保留已完成班次，只重置后面未洗部分

---

## 目录结构

```text
lab-glass-duty/
  app.py                     # Flask 入口
  config.py                  # 端口、名单、默认完成事实
  db.py                      # SQLite WAL 与连接管理
  schedule_logic.py          # 洗玻璃排班逻辑
  magnet_logic.py            # 洗磁子排班逻辑
  history_log.py             # 操作历史、撤销、恢复默认
  templates/ static/         # 前端页面与实验流程文档
  data/schedule.db           # 运行后生成（勿随意删生产库）
  wheels_aarch64/            # 3588 离线依赖轮子（本地生成，不进 Git）
  scripts/sync_code_3588.py  # 仅同步代码并重启 3588 服务（不覆盖生产库）
  scripts/deploy_to_3588.py  # 全量部署到 3588（含依赖）
  start.bat / start.ps1      # Windows 启动
  使用说明.md                 # 面向实验室同学的短说明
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

在 Windows 工程目录执行（仅更新代码并重启服务，**不会覆盖**板卡 `data/schedule.db`）：

```powershell
$env:LAB_BOARD_PASS="你的板卡root密码"
.\.venv\Scripts\python.exe scripts\sync_code_3588.py
```

如需全量初始化部署（含离线 `wheels_aarch64/` 依赖），请使用 `scripts\deploy_to_3588.py`（注意会上传本地 `data/schedule.db`，使用前先备份板卡库）。
