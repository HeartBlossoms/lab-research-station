from db import ensure_db, db_session
from schedule_logic import ensure_schedule_ready, get_current_pending_shift, get_adjacent_shifts

ensure_db()
with db_session(immediate=True) as conn:
    ensure_schedule_ready(conn)
    cur = get_current_pending_shift(conn)
    adj = get_adjacent_shifts(conn, cur)
    print("CURRENT", cur["member1_name"], cur["member2_name"], cur["shift_number"])
    print(
        "PREV",
        adj["previous"]["member1_name"],
        adj["previous"]["member2_name"],
        adj["previous"]["completed_at"],
    )
    if adj["next"]:
        print("NEXT", adj["next"]["member1_name"], adj["next"]["member2_name"])
    flag = conn.execute(
        "SELECT value FROM meta WHERE key='default_v3_two_done'"
    ).fetchone()
    print("FLAG", bool(flag))
