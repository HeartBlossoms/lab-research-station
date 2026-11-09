"""验收脚本：共享班表推进、一轮各 2 次、完成幂等、换班记录。"""
from __future__ import annotations

import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import config

config.DATABASE_PATH = ROOT / "data" / "acceptance.db"
if config.DATABASE_PATH.exists():
    config.DATABASE_PATH.unlink()
for suffix in ("-wal", "-shm"):
    p = Path(str(config.DATABASE_PATH) + suffix)
    if p.exists():
        p.unlink()

from db import db_session, ensure_db  # noqa: E402
import schedule_logic as logic  # noqa: E402


def main() -> None:
    ensure_db()

    # 生成并发布第 1 轮
    with db_session(immediate=True) as conn:
        admin = conn.execute(
            "SELECT id FROM members WHERE username = 'a'"
        ).fetchone()
        created = logic.create_draft_round(conn, admin["id"])
        rid = created["round_id"]
        ok, msg = logic.validate_shift_sequence(created["shifts"], None)
        assert ok, msg
        logic.publish_round(conn, rid)

    with db_session() as conn:
        s1 = logic.get_current_pending_shift(conn)
        s2 = logic.get_current_pending_shift(conn)
        assert s1 and s2 and s1["id"] == s2["id"]
        assert s1["shift_number"] == 1
        print("CHECK shared schedule OK:", s1["member1_name"], s1["member2_name"])

    # 并发完成：同一班最多记一次
    with db_session() as conn:
        current = logic.get_current_pending_shift(conn)
        m1, m2 = current["member1_id"], current["member2_id"]

    barrier = threading.Barrier(2)
    results: list[dict] = []
    lock = threading.Lock()

    shift_id = current["id"]

    def worker(member_id: int) -> None:
        barrier.wait()
        with db_session(immediate=True) as conn:
            result = logic.complete_current_shift(conn, member_id, shift_id)
        with lock:
            results.append(result)

    with ThreadPoolExecutor(max_workers=2) as ex:
        f1 = ex.submit(worker, m1)
        f2 = ex.submit(worker, m2)
        f1.result()
        f2.result()

    assert all(r.get("ok") for r in results), results
    assert sum(1 for r in results if not r.get("already_done")) == 1, results
    assert sum(1 for r in results if r.get("already_done")) == 1, results
    with db_session() as conn:
        done = conn.execute(
            "SELECT COUNT(*) AS c FROM shifts WHERE status = 'completed'"
        ).fetchone()["c"]
        assert done == 1
    print("CHECK concurrent complete OK")

    # 换班整组对调
    swapped = False
    with db_session() as conn:
        current = logic.get_current_pending_shift(conn)
        rid = current["round_id"]
        pending = [
            dict(s)
            for s in logic.get_shifts_for_round(conn, rid)
            if s["status"] == "pending"
        ]

    for i in range(len(pending)):
        for j in range(i + 1, len(pending)):
            a = pending[i]["shift_number"]
            b = pending[j]["shift_number"]
            actor_a = pending[i]["member1_id"]
            actor_b = pending[j]["member1_id"]
            with db_session(immediate=True) as conn:
                r1 = logic.propose_or_confirm_swap(conn, actor_a, a, b)
            with db_session(immediate=True) as conn:
                r2 = logic.propose_or_confirm_swap(conn, actor_b, a, b)
            if r2.get("status") == "completed":
                swapped = True
                print("CHECK swap OK:", r2.get("message"))
                break
            # 清理失败的 pending，便于下一对重试
            with db_session(immediate=True) as conn:
                conn.execute(
                    "UPDATE swap_requests SET status = 'cancelled' WHERE status = 'pending'"
                )
        if swapped:
            break
    assert swapped, "未能找到可成功对调的班次"

    with db_session() as conn:
        assert conn.execute("SELECT COUNT(*) AS c FROM swap_records").fetchone()["c"] >= 1

    # 完成剩余班次：每人本轮恰好 2 次
    for _ in range(20):
        with db_session(immediate=True) as conn:
            cur = logic.get_current_pending_shift(conn)
            if not cur:
                break
            result = logic.complete_current_shift(conn, cur["member1_id"])
            assert result["ok"], result

    with db_session() as conn:
        round_row = conn.execute(
            "SELECT * FROM rounds ORDER BY round_number ASC LIMIT 1"
        ).fetchone()
        assert round_row["status"] == "completed"
        for m in logic.ordered_members(conn):
            prog = logic.member_progress_in_round(conn, m["id"], round_row["id"])
            assert prog == {"done": 2, "total": 2}, (m["name"], prog)
        stats = {s["name"]: s["completed_count"] for s in logic.completion_stats(conn)}
        assert all(v == 2 for v in stats.values()), stats
        sw = dict(conn.execute("SELECT * FROM swap_records LIMIT 1").fetchone())
        print("CHECK round counts OK:", stats)
        print("CHECK swap record:", sw["shift_a_number"], "<->", sw["shift_b_number"])
        print("  before:", sw["before_a"], "/", sw["before_b"])
        print("  after:", sw["after_a"], "/", sw["after_b"])

    print("ACCEPTANCE_OK")


if __name__ == "__main__":
    main()
