"""应用配置。"""
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
DATABASE_PATH = DATA_DIR / "schedule.db"

# 校内部署默认监听所有网卡，便于手机访问
HOST = "0.0.0.0"
PORT = 8080

SECRET_KEY = "lab-glass-duty-change-me-in-production"
SESSION_COOKIE_NAME = "lab_glass_session"
PERMANENT_SESSION_LIFETIME_HOURS = 24 * 14

# 撤销 / 一键重置等敏感操作需要的管理员密码
ADMIN_PASSWORD = "admin"

# 七人真实名单（顺序用于第 1 轮标准模板）
# 默认已完成事实：
#   第 1 班 吴劲锐+王鹏超（2026-11-06）
#   第 2 班 韩旭+卢新福（2026-11-09）
# 当前待洗：第 3 班 崔颖璇+申亚杰
MEMBERS = [
    {"code": "A", "name": "吴劲锐"},
    {"code": "B", "name": "王鹏超"},
    {"code": "C", "name": "韩旭"},
    {"code": "D", "name": "卢新福"},
    {"code": "E", "name": "崔颖璇"},
    {"code": "F", "name": "申亚杰"},
    {"code": "G", "name": "刘渝凡"},
]

# 暂停排班的成员（保留历史记录，不参与洗玻璃与洗磁子排班）
INACTIVE_MEMBERS: set[str] = {
    "刘渝凡",
}

SHIFTS_PER_ROUND = len([m for m in MEMBERS if m["name"] not in INACTIVE_MEMBERS])
SHIFTS_PER_MEMBER = 2
TOTAL_ROUNDS = 14

# 默认班表里已经洗过的班次（事实，不可因调班误解）
INITIAL_COMPLETED = [
    {"shift_number": 1, "completed_at": "2026-11-06 12:00:00"},  # 吴劲锐+王鹏超
    {"shift_number": 2, "completed_at": "2026-11-09 12:00:00"},  # 韩旭+卢新福
]

# 后续排班避免同班的搭档（按姓名）
AVOID_PAIRS = [
    ("刘渝凡", "吴劲锐"),
]

# 洗磁子排班（独立于洗玻璃；按当前在岗 6 人，一轮 6 班，每人恰好 2 次）
MAGNET_SHIFTS = [
    ("申亚杰", "韩旭"),      # 1
    ("吴劲锐", "王鹏超"),    # 2
    ("崔颖璇", "卢新福"),    # 3
    ("申亚杰", "吴劲锐"),    # 4
    ("韩旭", "崔颖璇"),      # 5
    ("王鹏超", "卢新福"),    # 6
]
MAGNET_INITIAL_COMPLETED: list[dict] = []
