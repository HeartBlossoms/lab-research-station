"""洗磁子排班：独立于洗玻璃的一轮 7 班表。"""
from __future__ import annotations

from collections import Counter
import sqlite3
from itertools import permutations
from typing import Any

import json

import config
import history_log
from db import utc_now
from schedule_logic import (
    all_members,
    avoid_pair_sets,
    name_to_id,
    ordered_members,
    pair_label,
)


def ensure_magnet_tables(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS magnet_shifts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            shift_number INTEGER NOT NULL UNIQUE,
            member1_id INTEGER NOT NULL REFERENCES members(id),
            member2_id INTEGER NOT NULL REFERENCES members(id),
            status TEXT NOT NULL DEFAULT 'pending',
            completed_at TEXT,
            CHECK(member1_id <> member2_id)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS magnet_swap_records (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            shift_a_number INTEGER NOT NULL,
            shift_b_number INTEGER NOT NULL,
            before_a TEXT NOT NULL,
            before_b TEXT NOT NULL,
            after_a TEXT NOT NULL,
            after_b TEXT NOT NULL,
            participants TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
        """
    )


def _enrich(conn: sqlite3.Connection, row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    names = {m["id"]: m["name"] for m in all_members(conn)}
    data = dict(row)
    data["member1_name"] = names.get(data["member1_id"], "?")
    data["member2_name"] = names.get(data["member2_id"], "?")
    return data


def seed_magnet_schedule(conn: sqlite3.Connection) -> None:
    ensure_magnet_tables(conn)
    count = conn.execute("SELECT COUNT(*) AS c FROM magnet_shifts").fetchone()["c"]
    if count:
        return

    mapping = name_to_id(conn, include_inactive=True)
    missing = [
        name
        for pair in config.MAGNET_SHIFTS
        for name in pair
        if name not in mapping
    ]
    if missing:
        raise RuntimeError(f"洗磁子班表含未知姓名: {sorted(set(missing))}")

    for idx, (n1, n2) in enumerate(config.MAGNET_SHIFTS, start=1):
        conn.execute(
            """
            INSERT INTO magnet_shifts
                (shift_number, member1_id, member2_id, status, completed_at)
            VALUES (?, ?, ?, 'pending', NULL)
            """,
            (idx, mapping[n1], mapping[n2]),
        )

    for item in config.MAGNET_INITIAL_COMPLETED:
        conn.execute(
            """
            UPDATE magnet_shifts
            SET status = 'completed', completed_at = ?
            WHERE shift_number = ?
            """,
            (item["completed_at"], item["shift_number"]),
        )


def ensure_magnet_ready(conn: sqlite3.Connection) -> None:
    ensure_magnet_tables(conn)
    seed_magnet_schedule(conn)


def reset_magnet_schedule(conn: sqlite3.Connection) -> dict[str, Any]:
    """按 config.MAGNET_SHIFTS 重建本轮洗磁子班表（清空完成与调班记录）。"""
    ensure_magnet_tables(conn)
    conn.execute("DELETE FROM magnet_swap_records")
    conn.execute("DELETE FROM magnet_shifts")
    history_log.ensure_history_tables(conn)
    conn.execute(
        """
        UPDATE action_log
        SET undone = 1
        WHERE undone = 0 AND action_type LIKE 'magnet_%'
        """
    )
    seed_magnet_schedule(conn)
    current = get_current_magnet_shift(conn)
    return {
        "ok": True,
        "message": "已重建洗磁子第 1 轮班表",
        "current": current,
        "shifts": list_magnet_shifts(conn),
    }


def list_magnet_shifts(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    ensure_magnet_ready(conn)
    rows = conn.execute(
        """
        SELECT * FROM magnet_shifts
        ORDER BY shift_number ASC
        """
    ).fetchall()
    return [_enrich(conn, row) for row in rows]  # type: ignore[misc]


def get_current_magnet_shift(conn: sqlite3.Connection) -> dict[str, Any] | None:
    ensure_magnet_ready(conn)
    row = conn.execute(
        """
        SELECT * FROM magnet_shifts
        WHERE status = 'pending'
        ORDER BY shift_number ASC
        LIMIT 1
        """
    ).fetchone()
    return _enrich(conn, row)


def get_adjacent_magnet(
    conn: sqlite3.Connection,
    current: dict[str, Any] | None,
) -> dict[str, Any]:
    shifts = list_magnet_shifts(conn)
    previous = None
    nxt = None
    if current:
        for s in shifts:
            if s["shift_number"] == current["shift_number"] - 1:
                previous = s
            if s["shift_number"] == current["shift_number"] + 1:
                nxt = s
    else:
        done = [s for s in shifts if s["status"] == "completed"]
        previous = done[-1] if done else None
    waiting = current is None and bool(shifts) and all(
        s["status"] == "completed" for s in shifts
    )
    return {
        "previous": previous,
        "next": nxt,
        "waiting_all_done": waiting,
    }


def magnet_progress_board(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """每人计划 2 次；统计本轮已完成次数。"""
    members = ordered_members(conn)
    shifts = list_magnet_shifts(conn)
    counts = {m["id"]: 0 for m in members}
    for s in shifts:
        if s["status"] != "completed":
            continue
        counts[s["member1_id"]] = counts.get(s["member1_id"], 0) + 1
        counts[s["member2_id"]] = counts.get(s["member2_id"], 0) + 1
    return [
        {
            "name": m["name"],
            "done": counts.get(m["id"], 0),
            "total": 2,
        }
        for m in members
    ]


def complete_magnet_shift(
    conn: sqlite3.Connection,
    shift_id: int | None = None,
) -> dict[str, Any]:
    ensure_magnet_ready(conn)
    current = get_current_magnet_shift(conn)
    if shift_id is not None and (current is None or int(shift_id) != int(current["id"])):
        row = conn.execute(
            "SELECT * FROM magnet_shifts WHERE id = ?",
            (shift_id,),
        ).fetchone()
        if row and row["status"] == "completed":
            return {
                "ok": True,
                "already_done": True,
                "message": "该班洗磁子已完成，未重复记账",
            }
        return {"ok": False, "error": "不是当前待洗磁子班次，请刷新页面"}
    if current is None:
        return {"ok": False, "error": "洗磁子本轮已全部完成"}

    previous = get_adjacent_magnet(conn, current)["previous"]
    current_members = {current["member1_id"], current["member2_id"]}
    if previous and current_members.intersection((previous["member1_id"], previous["member2_id"])):
        return {"ok": False, "error": "当前洗磁子班与上一班有人重复，请先调班", "code": "consecutive_shift"}

    now = utc_now()
    conn.execute(
        """
        UPDATE magnet_shifts
        SET status = 'completed', completed_at = ?
        WHERE id = ? AND status = 'pending'
        """,
        (now, current["id"]),
    )
    history_log.ensure_history_tables(conn)
    history_log.log_action(
        conn,
        "magnet_complete",
        f"洗磁子完成：第 {current['shift_number']} 班（{current['member1_name']} · {current['member2_name']}）",
        {
            "shift_id": current["id"],
            "shift_number": current["shift_number"],
            "member1_id": current["member1_id"],
            "member2_id": current["member2_id"],
            "member1_name": current["member1_name"],
            "member2_name": current["member2_name"],
            "completed_at": now,
        },
    )
    nxt = get_current_magnet_shift(conn)
    return {
        "ok": True,
        "already_done": False,
        "message": (
            f"已完成洗磁子第 {current['shift_number']} 班："
            f"{current['member1_name']} · {current['member2_name']}"
        ),
        "next": nxt,
    }


def _validate_magnet_sequence(
    shifts: list[tuple[int, int]],
    statuses: list[str],
    avoid_sets: list[frozenset[int]] | None = None,
) -> tuple[bool, str]:
    target = len(shifts)
    if target < 4:
        return False, "班次数至少为 4"

    counts: dict[int, int] = {}
    for i, (a, b) in enumerate(shifts):
        if a == b:
            return False, f"第 {i + 1} 班两人不能相同"
        if statuses[i] == "pending" and avoid_sets and frozenset((a, b)) in avoid_sets:
            return False, f"第 {i + 1} 班含需分开的搭档"
        counts[a] = counts.get(a, 0) + 1
        counts[b] = counts.get(b, 0) + 1
        if i > 0 and set(shifts[i - 1]) & {a, b}:
            # 已完成相邻班不再强约束；只约束仍影响待办衔接的相邻班
            if statuses[i - 1] == "pending" or statuses[i] == "pending":
                return False, f"第 {i} 班与第 {i + 1} 班有人连续上岗"

    if sorted(counts.values()) != [2] * target:
        return False, "每人必须恰好上 2 班"
    return True, ""


def _search_magnet_repair(
    pairs: list[tuple[int, int]],
    statuses: list[str],
    current_index: int,
    new_current: tuple[int, int],
    later: list[int],
    leave_id: int,
    enter_id: int,
    avoid_sets: list[frozenset[int]],
    *,
    strict_avoid: bool,
) -> list[tuple[int, int]] | None:
    avoid_lookup = set(avoid_sets)
    if strict_avoid and frozenset(new_current) in avoid_lookup:
        return None
    if current_index > 0 and set(pairs[current_index - 1]) & set(new_current):
        return None

    pool: Counter[int] = Counter()
    orig_later_pairs: Counter[frozenset[int]] = Counter()
    for idx in later:
        a, b = pairs[idx]
        pool[a] += 1
        pool[b] += 1
        orig_later_pairs[frozenset((a, b))] += 1

    if pool[enter_id] <= 0:
        return None
    pool[enter_id] -= 1
    if pool[enter_id] == 0:
        del pool[enter_id]
    pool[leave_id] += 1

    later_set = set(later)
    work = pairs.copy()
    work[current_index] = new_current
    active_avoid = avoid_sets if strict_avoid else None

    best_score: tuple[int, int, int] | None = None
    best_seq: list[tuple[int, int]] | None = None

    def backtrack(pos: int, avoid_so_far: int, preserved: int, changed: int) -> None:
        nonlocal best_score, best_seq
        rem = len(later) - pos
        if rem == 0:
            if not _validate_magnet_sequence(work, statuses, active_avoid)[0]:
                return
            score = (avoid_so_far, -preserved, changed)
            if best_score is None or score < best_score:
                best_score = score
                best_seq = work.copy()
            return

        if max(pool.values(), default=0) > (rem + 1) // 2:
            return
        if best_score is not None:
            if avoid_so_far > best_score[0]:
                return
            if avoid_so_far == best_score[0] and -(preserved + rem) > best_score[1]:
                return

        idx = later[pos]
        left_set = frozenset(work[idx - 1]) if idx > 0 else None
        right_set = (
            frozenset(work[idx + 1])
            if idx + 1 < len(work) and (idx + 1) not in later_set
            else None
        )
        orig_here = frozenset(pairs[idx])
        available = sorted(m for m, c in pool.items() if c > 0)

        for i_u in range(len(available)):
            u = available[i_u]
            if left_set is not None and u in left_set:
                continue
            if right_set is not None and u in right_set:
                continue
            for i_v in range(i_u + 1, len(available)):
                v = available[i_v]
                if left_set is not None and v in left_set:
                    continue
                if right_set is not None and v in right_set:
                    continue
                fpair = frozenset((u, v))
                is_avoid = fpair in avoid_lookup
                if strict_avoid and is_avoid:
                    continue
                next_avoid = avoid_so_far + (1 if is_avoid else 0)
                if best_score is not None and next_avoid > best_score[0]:
                    continue

                pool[u] -= 1
                pool[v] -= 1
                was_orig = orig_later_pairs[fpair] > 0
                if was_orig:
                    orig_later_pairs[fpair] -= 1
                work[idx] = pairs[idx] if fpair == orig_here else (u, v)

                backtrack(
                    pos + 1,
                    next_avoid,
                    preserved + (1 if was_orig else 0),
                    changed + (0 if fpair == orig_here else 1),
                )

                if was_orig:
                    orig_later_pairs[fpair] += 1
                pool[u] += 1
                pool[v] += 1

    base_avoid = 1 if frozenset(new_current) in avoid_lookup else 0
    backtrack(0, base_avoid, 0, 0)
    return best_seq


def _plan_magnet_swap(
    shifts: list[dict[str, Any]],
    current_index: int,
    leave_id: int,
    enter_id: int,
    avoid_sets: list[frozenset[int]],
) -> tuple[list[tuple[int, int]] | None, int | None]:
    pairs = [(s["member1_id"], s["member2_id"]) for s in shifts]
    statuses = [s["status"] for s in shifts]
    new_current = tuple(enter_id if m == leave_id else m for m in pairs[current_index])
    later = [i for i in range(current_index + 1, len(shifts)) if statuses[i] == "pending"]
    enter_targets = [i for i in later if enter_id in pairs[i]]
    if not enter_targets:
        return None, None
    candidates = [i for i in enter_targets if leave_id not in pairs[i]]
    avoid_lookup = set(avoid_sets)

    def _count_avoid(seq: list[tuple[int, int]]) -> int:
        return sum(
            1
            for i, pair in enumerate(seq)
            if statuses[i] == "pending" and frozenset(pair) in avoid_lookup
        )

    def _plan_whole_pair(strict_avoid: bool) -> tuple[list[tuple[int, int]] | None, int | None]:
        active_avoid = avoid_sets if strict_avoid else None
        best = None
        for target in candidates:
            proposal = pairs.copy()
            proposal[current_index] = new_current
            proposal[target] = tuple(leave_id if m == enter_id else m for m in pairs[target])
            if _validate_magnet_sequence(proposal, statuses, active_avoid)[0]:
                score = (_count_avoid(proposal), 0, 0, target)
                if best is None or score < best[0]:
                    best = (score, proposal, target)
                continue

            # 整对调整后续待洗班的位置，保留各人的次数和已完成班次。
            for order in permutations(later):
                moved = sum(dst != src for dst, src in zip(later, order))
                distance = sum(abs(dst - src) for dst, src in zip(later, order))
                reordered = proposal.copy()
                for dst, src in zip(later, order):
                    reordered[dst] = proposal[src]
                if not _validate_magnet_sequence(reordered, statuses, active_avoid)[0]:
                    continue
                score = (_count_avoid(reordered), moved, distance, target)
                if best is None or score < best[0]:
                    best = (score, reordered, target)
        if best is not None:
            return best[1], best[2]
        return None, None

    # 1. 优先保持原搭档（直接对调或整对重排），并避开需分开的搭档
    planned, target = _plan_whole_pair(strict_avoid=True)
    if planned is not None:
        return planned, target

    # 2. 拆配后续待洗班（尽量保留原搭档，且避开需分开的搭档）
    repaired = _search_magnet_repair(
        pairs, statuses, current_index, new_current, later, leave_id, enter_id, avoid_sets,
        strict_avoid=True,
    )
    if repaired is not None:
        return repaired, enter_targets[0]

    # 3. 优先保证调班：放宽需分开搭档限制，仍优先保持原搭档
    planned_relaxed, target_relaxed = _plan_whole_pair(strict_avoid=False)
    if planned_relaxed is not None:
        return planned_relaxed, target_relaxed

    # 4. 放宽需分开搭档限制并拆配后续待洗班（尽量保留原搭档）
    repaired_relaxed = _search_magnet_repair(
        pairs, statuses, current_index, new_current, later, leave_id, enter_id, avoid_sets,
        strict_avoid=False,
    )
    if repaired_relaxed is not None:
        return repaired_relaxed, enter_targets[0]

    return None, None


def magnet_swap_form_options(conn: sqlite3.Connection) -> dict[str, Any]:
    """调班只针对当前班，候选人须有后续待洗班次。"""
    ensure_magnet_ready(conn)
    current = get_current_magnet_shift(conn)
    if not current:
        return {"leave_options": [], "enter_options": [], "current": None}
    leave_options = [
        {"member_id": current["member1_id"], "name": current["member1_name"]},
        {"member_id": current["member2_id"], "name": current["member2_name"]},
    ]
    on_duty = {current["member1_id"], current["member2_id"]}
    available = {
        s[key]
        for s in list_magnet_shifts(conn)
        if s["status"] == "pending" and s["shift_number"] > current["shift_number"]
        for key in ("member1_id", "member2_id")
    }
    enter_options = [
        {"member_id": m["id"], "name": m["name"]}
        for m in ordered_members(conn)
        if m["id"] in available - on_duty
    ]
    return {
        "leave_options": leave_options,
        "enter_options": enter_options,
        "current": current,
    }


def apply_magnet_person_swap(
    conn: sqlite3.Connection,
    leave_member_id: int,
    enter_member_id: int,
    expected_shift_id: int | None = None,
) -> dict[str, Any]:
    """单人调班：两人互换，各自原搭档继续留在原班。只调当前待洗班。"""
    ensure_magnet_ready(conn)
    if leave_member_id == enter_member_id:
        return {"ok": False, "error": "请选择两个不同的人"}

    current = get_current_magnet_shift(conn)
    if not current:
        return {"ok": False, "error": "当前没有待洗的洗磁子班次"}
    if expected_shift_id is not None and current["id"] != expected_shift_id:
        return {"ok": False, "error": "当前班次已更新，请确认新班次后再调班"}

    if leave_member_id not in (current["member1_id"], current["member2_id"]):
        return {"ok": False, "error": "只能调当前最近这一班的人"}
    if enter_member_id in (current["member1_id"], current["member2_id"]):
        return {"ok": False, "error": "两人已在同一班，无需对调"}

    all_shifts = list_magnet_shifts(conn)
    ia = next(i for i, s in enumerate(all_shifts) if s["id"] == current["id"])
    if not any(
        s["status"] == "pending" and enter_member_id in (s["member1_id"], s["member2_id"])
        for s in all_shifts[ia + 1:]
    ):
        return {"ok": False, "error": "换上来的人本轮没有后续待洗班次可对调"}
    sequence, ib = _plan_magnet_swap(
        all_shifts, ia, leave_member_id, enter_member_id, avoid_pair_sets(conn)
    )
    if sequence is None or ib is None:
        return {"ok": False, "error": "这两人对调后无法同时满足搭档和相邻班规则，请换一位候选人"}

    sa, sb = all_shifts[ia], all_shifts[ib]
    before_a = (sa["member1_id"], sa["member2_id"])
    before_b = (sb["member1_id"], sb["member2_id"])
    changes = []
    for shift, pair in zip(all_shifts, sequence):
        before = (shift["member1_id"], shift["member2_id"])
        if set(before) == set(pair):
            continue
        conn.execute(
            "UPDATE magnet_shifts SET member1_id = ?, member2_id = ? WHERE id = ?",
            (*pair, shift["id"]),
        )
        changes.append({"shift_number": shift["shift_number"], "before": before, "after": pair})

    leave_name = next(m["name"] for m in ordered_members(conn) if m["id"] == leave_member_id)
    enter_name = next(m["name"] for m in ordered_members(conn) if m["id"] == enter_member_id)
    before_a_label = pair_label(conn, before_a[0], before_a[1])
    before_b_label = pair_label(conn, before_b[0], before_b[1])
    after_a_label = pair_label(conn, sequence[ia][0], sequence[ia][1])
    after_b_label = pair_label(conn, sequence[ib][0], sequence[ib][1])

    extra = [
        f"第 {change['shift_number']} 班 {pair_label(conn, *change['after'])}"
        for change in changes
        if change["shift_number"] not in (sa["shift_number"], sb["shift_number"])
    ]
    suffix = f"。一并重排：{'、'.join(extra)}" if extra else ""
    participants = f"{leave_name} ↔ {enter_name}（洗磁子单人调班）{suffix}"
    conn.execute(
        """
        INSERT INTO magnet_swap_records
            (shift_a_number, shift_b_number, before_a, before_b,
             after_a, after_b, participants, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            sa["shift_number"],
            sb["shift_number"],
            before_a_label,
            before_b_label,
            after_a_label,
            after_b_label,
            participants,
            utc_now(),
        ),
    )
    history_log.ensure_history_tables(conn)
    history_log.log_action(
        conn,
        "magnet_swap",
        f"洗磁子调班：{leave_name} ↔ {enter_name}{suffix}",
        {
            "shift_a_number": sa["shift_number"],
            "shift_b_number": sb["shift_number"],
            "before_a": list(before_a),
            "before_b": list(before_b),
            "after_a": list(sequence[ia]),
            "after_b": list(sequence[ib]),
            "leave_name": leave_name,
            "enter_name": enter_name,
            "changes": changes,
        },
    )
    return {
        "ok": True,
        "message": f"洗磁子调班已生效：{leave_name} 与 {enter_name} 对调。本班现为 {after_a_label}{suffix}",
        "after_a": after_a_label,
        "after_b": after_b_label,
    }


def recent_magnet_swaps(conn: sqlite3.Connection, limit: int = 10) -> list[dict[str, Any]]:
    ensure_magnet_ready(conn)
    rows = conn.execute(
        """
        SELECT * FROM magnet_swap_records
        ORDER BY id DESC
        LIMIT ?
        """,
        (limit,),
    ).fetchall()
    return [dict(r) for r in rows]


def magnet_completion_stats(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    members = ordered_members(conn)
    shifts = list_magnet_shifts(conn)
    counts = {m["id"]: 0 for m in members}
    for s in shifts:
        if s["status"] != "completed":
            continue
        counts[s["member1_id"]] = counts.get(s["member1_id"], 0) + 1
        counts[s["member2_id"]] = counts.get(s["member2_id"], 0) + 1
    return [
        {
            "id": m["id"],
            "name": m["name"],
            "completed_count": counts.get(m["id"], 0),
        }
        for m in members
    ]


def latest_magnet_undoable(conn: sqlite3.Connection) -> dict[str, Any] | None:
    history_log.ensure_history_tables(conn)
    row = conn.execute(
        """
        SELECT * FROM action_log
        WHERE undone = 0
          AND action_type IN ('magnet_complete', 'magnet_swap')
        ORDER BY id DESC
        LIMIT 1
        """
    ).fetchone()
    return dict(row) if row else None


def undo_magnet_last(conn: sqlite3.Connection) -> dict[str, Any]:
    ensure_magnet_ready(conn)
    history_log.ensure_history_tables(conn)
    item = latest_magnet_undoable(conn)
    if not item:
        return {"ok": False, "error": "没有可撤销的洗磁子操作"}

    payload = json.loads(item["payload"])
    action_type = item["action_type"]

    if action_type == "magnet_complete":
        shift_id = payload["shift_id"]
        row = conn.execute(
            "SELECT * FROM magnet_shifts WHERE id = ?",
            (shift_id,),
        ).fetchone()
        if not row or row["status"] != "completed":
            return {"ok": False, "error": "该完成记录已变化，无法撤销"}
        later = conn.execute(
            """
            SELECT id FROM magnet_shifts
            WHERE status = 'completed' AND shift_number > ?
            LIMIT 1
            """,
            (payload["shift_number"],),
        ).fetchone()
        if later:
            return {"ok": False, "error": "后面已有完成记录，请先撤销更新的操作"}
        conn.execute(
            """
            UPDATE magnet_shifts
            SET status = 'pending', completed_at = NULL
            WHERE id = ?
            """,
            (shift_id,),
        )
        # 旧版有用一次登记调整后续班次的记录，撤销时也需恢复原班表。
        for change in payload.get("assignment_changes", []):
            conn.execute(
                "UPDATE magnet_shifts SET member1_id = ?, member2_id = ? WHERE id = ?",
                (*change["before"], change["shift_id"]),
            )
        summary = f"撤销洗磁子完成：第 {payload['shift_number']} 班"

    elif action_type == "magnet_swap":
        changes = payload.get("changes") or [
            {"shift_number": payload["shift_a_number"], "before": payload["before_a"]},
            {"shift_number": payload["shift_b_number"], "before": payload["before_b"]},
        ]
        for change in changes:
            conn.execute(
                """
                UPDATE magnet_shifts SET member1_id = ?, member2_id = ?
                WHERE shift_number = ?
                """,
                (*change["before"], change["shift_number"]),
            )
        conn.execute(
            """
            DELETE FROM magnet_swap_records
            WHERE id = (
                SELECT id FROM magnet_swap_records
                ORDER BY id DESC
                LIMIT 1
            )
            """
        )
        summary = (
            f"撤销洗磁子调班：{payload.get('leave_name')} ↔ {payload.get('enter_name')}"
        )
    else:
        return {"ok": False, "error": "不支持撤销该操作"}

    conn.execute(
        "UPDATE action_log SET undone = 1 WHERE id = ?",
        (item["id"],),
    )
    history_log.log_action(conn, "magnet_undo", summary, {"undone_id": item["id"]})
    return {"ok": True, "message": summary}


def magnet_history_payload(conn: sqlite3.Connection) -> dict[str, Any]:
    ensure_magnet_ready(conn)
    history_log.ensure_history_tables(conn)
    completions = [
        s
        for s in list_magnet_shifts(conn)
        if s["status"] == "completed"
    ]
    completions.sort(key=lambda s: s["shift_number"], reverse=True)
    actions = conn.execute(
        """
        SELECT * FROM action_log
        WHERE action_type LIKE 'magnet_%'
        ORDER BY id DESC
        LIMIT 80
        """
    ).fetchall()
    undoable = latest_magnet_undoable(conn)
    return {
        "magnet_completions": completions,
        "magnet_swaps": recent_magnet_swaps(conn, limit=40),
        "magnet_actions": [dict(a) for a in actions],
        "magnet_stats": magnet_completion_stats(conn),
        "magnet_can_undo": undoable is not None,
        "magnet_undo_hint": undoable["summary"] if undoable else "",
    }
