from db import ensure_db, get_connection
from schedule_logic import get_current_pending_shift, get_adjacent_shifts

ensure_db()
conn = get_connection()
print("tables", [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()])
print("members cols", [r[1] for r in conn.execute("PRAGMA table_info(members)").fetchall()])
print("member count", conn.execute("select count(*) from members").fetchone()[0])
print("round count", conn.execute("select count(*) from rounds").fetchone()[0])
cur = get_current_pending_shift(conn)
print("current", cur["member1_name"] if cur else None, cur["member2_name"] if cur else None)
adj = get_adjacent_shifts(conn, cur)
print("prev", adj["previous"]["member1_name"] if adj["previous"] else None)
print("next", adj["next"]["member1_name"] if adj["next"] else None)
