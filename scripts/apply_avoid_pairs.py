from db import db_session, ensure_db
from schedule_logic import (
    ensure_schedule_ready,
    get_shifts_for_round,
    name_to_id,
    get_current_pending_shift,
)

ensure_db()
with db_session(immediate=True) as conn:
    conn.execute("DELETE FROM meta WHERE key = 'avoid_liu_wu_v1'")
    ensure_schedule_ready(conn)
    mapping = name_to_id(conn)
    avoid = frozenset((mapping["刘渝凡"], mapping["吴劲锐"]))
    bad = []
    for rn in range(1, 15):
        row = conn.execute(
            "SELECT id FROM rounds WHERE round_number = ?", (rn,)
        ).fetchone()
        for s in get_shifts_for_round(conn, row["id"]):
            if frozenset((s["member1_id"], s["member2_id"])) == avoid:
                bad.append(
                    (
                        rn,
                        s["shift_number"],
                        s["member1_name"],
                        s["member2_name"],
                        s["status"],
                    )
                )
    print("BAD_PAIRS", bad)
    print("ROUNDS", conn.execute("SELECT COUNT(*) AS c FROM rounds").fetchone()["c"])
    cur = get_current_pending_shift(conn)
    print(
        "CURRENT",
        cur["member1_name"],
        cur["member2_name"],
        "S",
        cur["shift_number"],
    )
