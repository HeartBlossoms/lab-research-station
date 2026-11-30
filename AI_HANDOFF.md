# AI 交接文档 · 实验室科研服务站（lab-research-station）

> 给接手的 AI：先读本文，再改代码。用户名亚杰；仓库与板卡都是生产在用的实验室科研服务站。

**最后同步时间**：2026-11-30  
**GitHub**：https://github.com/HeartBlossoms/lab-research-station（`main`）  
**本机路径**：`E:\cursor_project\lab-glass-duty`  
**板卡入口**：http://10.51.6.100:8080/  
**板卡部署**：`/opt/lab-glass-duty` · systemd 服务 `lab-glass-duty`

---

## 1. 产品是什么

校内网 Flask + SQLite 轮班站，两种值日互不影响：

| 模式 | 规则 | 页面 |
|------|------|------|
| **洗玻璃** | 7 人、每班 2 人、每轮 7 班、库内预排约 14 轮 | 首页当前班 + `/schedule` **只展示本轮 7 班** |
| **洗磁子** | 单轮 7 班、每人 2 次 | 同上结构，逻辑在 `magnet_logic.py` |

- 免登录；撤销 / 恢复默认需要管理员密码（`config.ADMIN_PASSWORD`，默认 `admin`）。
- UI：软消费风（`static/css/style.css`），双 duty 切换在 `static/js/app.js` + `templates/base.html`。

---

## 2. 用户明确要求（不要再误解）

1. **排班页**（`/schedule`）：洗玻璃、洗磁子都只展示**本轮全部班次**（7 班），不要列出后面很多轮。
2. **已完成班次**：普通**灰色**即可（`.shift-item.done`），不要绿色条、底色装饰。
3. **当前待洗**：继续高亮（`.current-shift`）。
4. **后面轮次虽然不展示，但必须在库里维护**。洗玻璃有人**调班**后，要**立刻重排后续预排轮次**（`regenerate_future_rounds`），实时更新。
5. 并发：完成写库用 `BEGIN IMMEDIATE` + `UPDATE … AND status='pending'`，防双记。

曾误做过「整库只留一班 pending、完成后即时生成下一班」；**已回滚**。若再看到 `glass_single_shift_v1` / `migrate_to_single_shift_mode`，那是旧方向，不要恢复，除非用户明确要求。

---

## 3. 关键代码地图

| 文件 | 职责 |
|------|------|
| `app.py` | 路由；写操作 `db_session(immediate=True)` |
| `db.py` | SQLite WAL、`db_session` |
| `config.py` | 成员、避开搭档、端口、密码、轮次数 |
| `schedule_logic.py` | 洗玻璃生成 / 完成 / 调班 / 后续轮重排 / 损坏修复 |
| `magnet_logic.py` | 洗磁子 |
| `history_log.py` | 操作日志、撤销、默认快照、重置保留已完成 |
| `templates/schedule.html` | **本轮**班表 UI |
| `templates/index.html` | 首页当前班 + 协议步骤 |
| `templates/swap.html` | 调班 |
| `scripts/sync_code_3588.py` | 同步代码到板卡并重启（不重装 wheels） |
| `scripts/deploy_to_3588.py` | 全量部署（含离线 wheels） |

---

## 4. 洗玻璃关键逻辑（接手必看）

### 启动修复

`ensure_schedule_ready()` → 若曾被裁成单班、或某轮班次数 ≠ 7：

- `restore_full_rounds_if_truncated()`：收集已完成事实 → `bootstrap_schedule()` → 回写已完成 → 删掉 `glass_single_shift_v1`。

### 调班后重排后续轮

`apply_person_swap()` 成功后：

```text
regenerate_future_rounds(conn, from_round=当前轮号+1)
```

- 锚点 = **当前轮第 7 班**（本轮内调班若改到末班，后续会跟着变）。
- 若只改了本轮中间班、末班不变，重排后后续内容可能与原来相同——这是预期。
- 撤销调班（`history_log.undo_last`）会再按恢复后的本轮重排一次。

### 完成班次

`complete_current_shift()`：幂等；本轮 pending 清空则 `rounds.status=completed`，下一轮早已预排在库里。

---

## 5. 板卡运维

```powershell
$env:LAB_BOARD_PASS='<板卡 root 密码>'   # 机主私密；勿写入公开文档或 commit
& .\.venv\Scripts\python.exe scripts\sync_code_3588.py
```

- SSH：`root@10.51.6.100`
- 服务：`systemctl status|restart lab-glass-duty`
- 板卡库与本机 `data/schedule.db` **不是同一份**；本机测试会污染本地库，以板卡为准。
- 同步脚本会跳过 `data/`，**不会覆盖板卡数据库**。

---

## 6. 当前板卡数据快照（2026-11-14 探测）

洗玻璃第 1 轮：

| 班 | 状态 | 搭档 |
|----|------|------|
| 1 | completed | 吴劲锐 · 王鹏超 |
| 2 | completed | 韩旭 · 卢新福 |
| 3 | completed | 崔颖璇 · 申亚杰 |
| 4 | **pending（当前）** | 王鹏超 · 吴劲锐 |
| 5–7 | pending | 刘渝凡·韩旭 / 卢新福·崔颖璇 / 申亚杰·刘渝凡 |

洗磁子：第 1 班待洗 申亚杰 · 卢新福，其后 6 班均 pending。  
库内洗玻璃约 14 轮仍在；页面只露本轮。

---

## 7. 未提交 / 勿当产品代码

这些多是摄像头或临时探测，**不要当排班功能依赖**：

- `scripts/probe_*.py`、`check_xl9535.py`、`enable_cam2_*`、`strings_cam2_dtbo.py`
- `scripts/_old_*`、`_probe_*`、`_remote_swap_test*`（临时文件，可删）

已有用的脚本：`sync_code_3588.py`、`deploy_to_3588.py`、`push_github.py`。

---

## 8. 建议接手第一步

1. `git pull` 最新 `main`，读本文件 + `README.md`。
2. 浏览器打开 http://10.51.6.100:8080/?duty=glass 与 `duty=magnet`，再看 `/schedule`。
3. 改代码后用 `scripts/sync_code_3588.py` 同步板卡；用户要入库时再 commit + push。
4. **不要**再改回「只保留一班 pending」 unless 用户明确说。
5. 调班 / 完成 / 撤销相关改动，注意后续轮与撤销一致性。

---

## 9. 已知坑

- PowerShell 里嵌套 Python/`\"` 极易炸；远程验证请写成 `.py` 再 SFTP 执行。
- Windows 下 `git show ... > file` 可能写成 UTF-16；用 Python `subprocess` 写 bytes。
- 本机 `data/schedule.db` 可能被测试脚本改过，与板卡不一致。
- 避开搭档：`config.AVOID_PAIRS`（刘渝凡 / 吴劲锐）；调班校验会拦。

---

## 10. 一句话现状

排班页只展示本轮 7 班、已完成灰色；洗玻璃库内仍预排多轮，调班会重排后续轮；板卡已跑通；把剩余产品改动 commit 后交给下一位即可。
