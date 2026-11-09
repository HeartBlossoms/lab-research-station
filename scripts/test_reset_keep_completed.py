import sys

sys.stdout.reconfigure(encoding="utf-8")

from db import db_session, ensure_db
from schedule_logic import (
    bootstrap_schedule,
    complete_current_shift,
    get_current_pending_shift,
    get_shifts_for_round,
)
import history_log


ensure_db()
with db_session(immediate=True) as conn:
    bootstrap_schedule(conn)
    cur = get_current_pending_shift(conn)
    assert cur["member1_name"] == "崔颖璇"
    complete_current_shift(conn, None, cur["id"])
    cur2 = get_current_pending_shift(conn)
    # 对当前班做一次调班，后面恢复时应清掉未洗部分的调班
    from schedule_logic import apply_person_swap

    leave = cur2["member1_id"]
    enter_options = [
        m
        for m in conn.execute("SELECT id, name FROM members").fetchall()
        if m["id"] not in (cur2["member1_id"], cur2["member2_id"])
    ]
    apply_person_swap(conn, leave, enter_options[0]["id"])

    result = history_log.reset_to_default(conn)
    print("RESET", result)

    r1 = conn.execute("SELECT id FROM rounds WHERE round_number=1").fetchone()
    shifts = get_shifts_for_round(conn, r1["id"])
    for s in shifts:
        print(s["shift_number"], s["member1_name"], s["member2_name"], s["status"], s["completed_at"])

    assert shifts[0]["status"] == "completed"
    assert shifts[1]["status"] == "completed"
    assert shifts[2]["status"] == "completed"  # 刚完成的第 3 班保留
    assert shifts[2]["member1_name"] == "崔颖璇"
    assert shifts[3]["status"] == "pending"
    cur3 = get_current_pending_shift(conn)
    print("CURRENT_AFTER", cur3["member1_name"], cur3["member2_name"], cur3["shift_number"])
    print("OK")
