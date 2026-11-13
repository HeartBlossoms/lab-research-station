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

SHIFTS_PER_ROUND = 7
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

# 洗磁子排班（独立于洗玻璃；一轮 7 班，每人恰好 2 次）
# 事实：第 1 班 韩旭+王鹏超 已完成；第 2 班 申亚杰+卢新福 待开始
MAGNET_SHIFTS = [
    ("韩旭", "王鹏超"),      # 1 已洗
    ("申亚杰", "卢新福"),    # 2 当前待洗
    ("吴劲锐", "崔颖璇"),    # 3
    ("刘渝凡", "王鹏超"),    # 4
    ("吴劲锐", "韩旭"),      # 5
    ("崔颖璇", "卢新福"),    # 6
    ("刘渝凡", "申亚杰"),    # 7
]
MAGNET_INITIAL_COMPLETED = [
    {"shift_number": 1, "completed_at": "2026-11-13 12:00:00"},
]
