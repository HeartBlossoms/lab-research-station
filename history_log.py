"""类 git 的操作历史：记录、撤销、默认快照。"""
from __future__ import annotations

import json
import sqlite3
from typing import Any

from db import utc_now


def ensure_history_tables(conn: sqlite3.Connection) -> None:
    # executescript 会隐式提交，导致调用方的 BEGIN IMMEDIATE 提前结束。
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS action_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            action_type TEXT NOT NULL,
            summary TEXT NOT NULL,
            payload TEXT NOT NULL,
            created_at TEXT NOT NULL,
            undone INTEGER NOT NULL DEFAULT 0
        );
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS schedule_snapshots (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE,
            data TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        """
    )


def dump_schedule(conn: sqlite3.Connection) -> dict[str, Any]:
    rounds = [
        dict(r)
        for r in conn.execute(
            "SELECT id, round_number, status, created_at, published_at FROM rounds ORDER BY round_number"
        ).fetchall()
    ]
    shifts = [
        dict(s)
        for s in conn.execute(
            """
            SELECT id, round_id, shift_number, member1_id, member2_id,
                   status, completed_at, completed_by
            FROM shifts
            ORDER BY round_id, shift_number
            """
        ).fetchall()
    ]
    swaps = [
        dict(s)
        for s in conn.execute(
            """
            SELECT round_id, shift_a_number, shift_b_number, before_a, before_b,
                   after_a, after_b, participants, created_at
            FROM swap_records
            ORDER BY id
            """
        ).fetchall()
    ]
    return {"rounds": rounds, "shifts": shifts, "swaps": swaps}


def restore_schedule(conn: sqlite3.Connection, data: dict[str, Any]) -> None:
    conn.execute("DELETE FROM swap_records")
    conn.execute("DELETE FROM shifts")
    conn.execute("DELETE FROM rounds")

    id_map: dict[int, int] = {}
    for r in data["rounds"]:
        cur = conn.execute(
            """
            INSERT INTO rounds (round_number, status, created_at, published_at)
            VALUES (?, ?, ?, ?)
            """,
            (r["round_number"], r["status"], r["created_at"], r.get("published_at")),
        )
        id_map[r["id"]] = int(cur.lastrowid)

    for s in data["shifts"]:
        new_round_id = id_map[s["round_id"]]
        conn.execute(
            """
            INSERT INTO shifts
                (round_id, shift_number, member1_id, member2_id, status, completed_at, completed_by)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                new_round_id,
                s["shift_number"],
                s["member1_id"],
                s["member2_id"],
                s["status"],
                s.get("completed_at"),
                s.get("completed_by"),
            ),
        )

    for sw in data.get("swaps", []):
        new_round_id = id_map[sw["round_id"]]
        conn.execute(
            """
            INSERT INTO swap_records
                (round_id, shift_a_number, shift_b_number, before_a, before_b,
                 after_a, after_b, participants, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                new_round_id,
                sw["shift_a_number"],
                sw["shift_b_number"],
                sw["before_a"],
                sw["before_b"],
                sw["after_a"],
                sw["after_b"],
                sw["participants"],
                sw["created_at"],
            ),
        )


def save_named_snapshot(conn: sqlite3.Connection, name: str) -> None:
    data = dump_schedule(conn)
    conn.execute(
        """
        INSERT INTO schedule_snapshots (name, data, created_at)
        VALUES (?, ?, ?)
        ON CONFLICT(name) DO UPDATE SET
            data = excluded.data,
            created_at = excluded.created_at
        """,
        (name, json.dumps(data, ensure_ascii=False), utc_now()),
    )


def load_named_snapshot(conn: sqlite3.Connection, name: str) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT data FROM schedule_snapshots WHERE name = ?",
        (name,),
    ).fetchone()
    if not row:
        return None
    return json.loads(row["data"])


def log_action(
    conn: sqlite3.Connection,
    action_type: str,
    summary: str,
    payload: dict[str, Any],
) -> int:
    cur = conn.execute(
        """
        INSERT INTO action_log (action_type, summary, payload, created_at, undone)
        VALUES (?, ?, ?, ?, 0)
        """,
        (action_type, summary, json.dumps(payload, ensure_ascii=False), utc_now()),
    )
    return int(cur.lastrowid)


def list_actions(conn: sqlite3.Connection, limit: int = 100) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT * FROM action_log
        ORDER BY id DESC
        LIMIT ?
        """,
        (limit,),
    ).fetchall()
    return [dict(r) for r in rows]


def latest_undoable(conn: sqlite3.Connection) -> dict[str, Any] | None:
    row = conn.execute(
        """
        SELECT * FROM action_log
        WHERE undone = 0
          AND action_type IN ('complete', 'swap', 'reset')
        ORDER BY id DESC
        LIMIT 1
        """
    ).fetchone()
    return dict(row) if row else None


def undo_last(conn: sqlite3.Connection) -> dict[str, Any]:
    ensure_history_tables(conn)
    item = latest_undoable(conn)
    if not item:
        return {"ok": False, "error": "没有可撤销的操作"}

    payload = json.loads(item["payload"])
    action_type = item["action_type"]

    if action_type == "complete":
        shift_id = payload["shift_id"]
        # 只能撤销「当前最后一次完成」对应班次仍为已完成
        row = conn.execute("SELECT * FROM shifts WHERE id = ?", (shift_id,)).fetchone()
        if not row or row["status"] != "completed":
            return {"ok": False, "error": "该完成记录已变化，无法撤销"}
        # 其后不能再有更新的完成
        later = conn.execute(
            """
            SELECT s.id FROM shifts s
            JOIN rounds r ON r.id = s.round_id
            WHERE s.status = 'completed'
              AND (
                r.round_number > ?
                OR (r.round_number = ? AND s.shift_number > ?)
              )
            LIMIT 1
            """,
            (payload["round_number"], payload["round_number"], payload["shift_number"]),
        ).fetchone()
        if later:
            return {"ok": False, "error": "后面已有完成记录，请先撤销更新的操作"}

        conn.execute(
            """
            UPDATE shifts
            SET status = 'pending', completed_at = NULL, completed_by = NULL
            WHERE id = ?
            """,
            (shift_id,),
        )
        if payload.get("round_was_completed"):
            conn.execute(
                "UPDATE rounds SET status = 'published' WHERE id = ?",
                (payload["round_id"],),
            )
        summary = f"撤销完成：第 {payload['round_number']} 轮第 {payload['shift_number']} 班"

    elif action_type == "swap":
        round_id = payload["round_id"]
        before_a = payload["before_a"]
        before_b = payload["before_b"]
        conn.execute(
            """
            UPDATE shifts SET member1_id = ?, member2_id = ?
            WHERE round_id = ? AND shift_number = ?
            """,
            (before_a[0], before_a[1], round_id, payload["shift_a_number"]),
        )
        conn.execute(
            """
            UPDATE shifts SET member1_id = ?, member2_id = ?
            WHERE round_id = ? AND shift_number = ?
            """,
            (before_b[0], before_b[1], round_id, payload["shift_b_number"]),
        )
        # 删除对应调班展示记录（按时间近似匹配最近一条）
        conn.execute(
            """
            DELETE FROM swap_records
            WHERE id = (
                SELECT id FROM swap_records
                WHERE round_id = ?
                  AND shift_a_number = ?
                  AND shift_b_number = ?
                ORDER BY id DESC
                LIMIT 1
            )
            """,
            (round_id, payload["shift_a_number"], payload["shift_b_number"]),
        )
        # 调班时曾重排后续轮；撤销后按恢复的本轮末班再排一次
        if payload.get("refreshed_future", True):
            import schedule_logic

            round_row = conn.execute(
                "SELECT round_number FROM rounds WHERE id = ?",
                (round_id,),
            ).fetchone()
            if round_row:
                schedule_logic.regenerate_future_rounds(
                    conn, from_round=int(round_row["round_number"]) + 1
                )
        summary = f"撤销调班：{payload.get('leave_name')} ↔ {payload.get('enter_name')}"

    elif action_type == "reset":
        before = payload.get("before")
        if not before:
            return {"ok": False, "error": "缺少重置前快照，无法撤销"}
        restore_schedule(conn, before)
        summary = "撤销重置，已恢复重置前班表"

    else:
        return {"ok": False, "error": "该操作不可撤销"}

    conn.execute("UPDATE action_log SET undone = 1 WHERE id = ?", (item["id"],))
    log_action(
        conn,
        "undo",
        summary,
        {"undone_action_id": item["id"], "undone_type": action_type},
    )
    return {"ok": True, "message": summary}


def _collect_completed_facts(conn: sqlite3.Connection) -> dict[tuple[int, int], dict[str, Any]]:
    """收集已经点过「完成本次」的事实，按 (轮次号, 班次号) 索引。"""
    rows = conn.execute(
        """
        SELECT r.round_number, s.shift_number, s.member1_id, s.member2_id,
               s.completed_at, s.completed_by
        FROM shifts s
        JOIN rounds r ON r.id = s.round_id
        WHERE s.status = 'completed'
        ORDER BY r.round_number, s.shift_number
        """
    ).fetchall()
    facts: dict[tuple[int, int], dict[str, Any]] = {}
    for row in rows:
        facts[(row["round_number"], row["shift_number"])] = {
            "member1_id": row["member1_id"],
            "member2_id": row["member2_id"],
            "completed_at": row["completed_at"],
            "completed_by": row["completed_by"],
        }
    return facts


def _refresh_round_statuses(conn: sqlite3.Connection) -> None:
    rounds = conn.execute("SELECT id FROM rounds").fetchall()
    for r in rounds:
        pending = conn.execute(
            """
            SELECT COUNT(*) AS c FROM shifts
            WHERE round_id = ? AND status = 'pending'
            """,
            (r["id"],),
        ).fetchone()["c"]
        conn.execute(
            "UPDATE rounds SET status = ? WHERE id = ?",
            ("completed" if pending == 0 else "published", r["id"]),
        )


def reset_to_default(conn: sqlite3.Connection) -> dict[str, Any]:
    """恢复默认排班，但保留已经洗过的班次事实；只重置后面未洗的班。"""
    import schedule_logic

    ensure_history_tables(conn)
    snap = load_named_snapshot(conn, "default")
    if not snap:
        return {"ok": False, "error": "尚无默认班表快照，请先重新初始化"}

    before = dump_schedule(conn)
    completed_facts = _collect_completed_facts(conn)
    conn.execute("SAVEPOINT reset_glass_schedule")
    restore_schedule(conn, snap)

    kept = 0
    for (round_number, shift_number), fact in completed_facts.items():
        round_row = conn.execute(
            "SELECT id FROM rounds WHERE round_number = ?",
            (round_number,),
        ).fetchone()
        if not round_row:
            continue
        conn.execute(
            """
            UPDATE shifts
            SET member1_id = ?, member2_id = ?,
                status = 'completed',
                completed_at = ?, completed_by = ?
            WHERE round_id = ? AND shift_number = ?
            """,
            (
                fact["member1_id"],
                fact["member2_id"],
                fact["completed_at"],
                fact["completed_by"],
                round_row["id"],
                shift_number,
            ),
        )
        kept += 1

    # 默认快照里的调班展示记录，若对应班次已实际洗过则保留事实优先；
    # 未洗班次按默认表，并清掉「仅影响未洗班」的临时调班记录会随 restore 还原。
    _refresh_round_statuses(conn)

    refreshed_rounds: list[int] = []
    kept_current_round = False
    if schedule_logic.has_pending_adjacency_conflict(conn):
        # 默认班表与实际完成的搭档冲突时，保留有完成记录的轮次，
        # 从该轮末班往后重新生成尚未开始的轮次。
        conn.execute("ROLLBACK TO reset_glass_schedule")
        last_completed_round = max((number for number, _ in completed_facts), default=0)
        try:
            if last_completed_round:
                result = schedule_logic.regenerate_future_rounds(
                    conn, from_round=last_completed_round + 1
                )
                refreshed_rounds = result["rounds"]
                kept_current_round = not schedule_logic.has_pending_adjacency_conflict(conn)
        except ValueError:
            kept_current_round = False
        if not kept_current_round:
            conn.execute("ROLLBACK TO reset_glass_schedule")
            conn.execute("RELEASE reset_glass_schedule")
            return {"ok": False, "error": "恢复会造成相邻班次有人连续上岗，已保留原班表"}
    conn.execute("RELEASE reset_glass_schedule")

    if kept_current_round:
        summary = f"已保留已开始轮次的排班，重新生成 {len(refreshed_rounds)} 个后续轮次"
    elif kept:
        summary = f"一键恢复默认排班表（已保留 {kept} 个已洗班次，仅重置后面未洗班次）"
    else:
        summary = "一键恢复默认排班表"
    log_action(
        conn,
        "reset",
        summary,
        {"before": before, "kept_completed": kept},
    )
    return {"ok": True, "message": summary}
