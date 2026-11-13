"""本地验证洗玻璃单班模式。"""
from db import db_session, ensure_db
import schedule_logic as logic


def main() -> None:
    ensure_db()
    with db_session(immediate=True) as conn:
        logic.ensure_schedule_ready(conn)
        cur = logic.get_current_pending_shift(conn)
        pending = conn.execute(
            "SELECT COUNT(*) AS c FROM shifts WHERE status='pending'"
        ).fetchone()["c"]
        adj = logic.get_adjacent_shifts(conn, cur)
        print(
            "current",
            None
            if not cur
            else f"{cur['member1_name']}+{cur['member2_name']} #{cur['shift_number']} id={cur['id']}",
        )
        print("pending_count", pending)
        nxt = adj.get("next")
        print(
            "next_preview",
            None if not nxt else f"{nxt['member1_name']}+{nxt['member2_name']}",
        )
        if not cur:
            return

        r1 = logic.complete_current_shift(conn, None, cur["id"])
        print("complete1", r1.get("ok"), r1.get("already_done"), r1.get("message"))
        cur2 = logic.get_current_pending_shift(conn)
        pending2 = conn.execute(
            "SELECT COUNT(*) AS c FROM shifts WHERE status='pending'"
        ).fetchone()["c"]
        print(
            "after",
            None
            if not cur2
            else f"{cur2['member1_name']}+{cur2['member2_name']} #{cur2['shift_number']}",
            "pending",
            pending2,
        )

        r2 = logic.complete_current_shift(conn, None, cur["id"])
        print("complete_same_again", r2)

        r3 = logic.complete_current_shift(conn, None, cur["id"] + 99999)
        print("complete_missing", r3)

        # 模拟两人几乎同时点：第二人拿着已完成的 shift_id
        if cur2:
            # 先把当前班完成
            r4 = logic.complete_current_shift(conn, None, cur2["id"])
            print("complete2", r4.get("ok"), r4.get("message"))
            # 再用旧 id
            r5 = logic.complete_current_shift(conn, None, cur2["id"])
            print("stale_or_done", r5)


if __name__ == "__main__":
    main()
