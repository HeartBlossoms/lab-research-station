"""排班生成、完成班次、单人调班。"""
from __future__ import annotations

import itertools
import sqlite3
from typing import Any

import config
import history_log
from db import utc_now


def ordered_members(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        """
        SELECT * FROM members
        WHERE active = 1
        ORDER BY sort_order ASC, id ASC
        """
    ).fetchall()


def member_map(conn: sqlite3.Connection) -> dict[int, sqlite3.Row]:
    return {row["id"]: row for row in ordered_members(conn)}


def name_to_id(conn: sqlite3.Connection) -> dict[str, int]:
    return {row["name"]: row["id"] for row in ordered_members(conn)}


def pair_label(conn: sqlite3.Connection, m1: int, m2: int) -> str:
    names = member_map(conn)
    return f"{names[m1]['name']} + {names[m2]['name']}"


def build_shifts_from_order(member_ids: list[int]) -> list[tuple[int, int]]:
    """标准 7 班模板：A+B → C+D → E+F → G+A → B+C → D+E → F+G。"""
    n = len(member_ids)
    if n != config.SHIFTS_PER_ROUND:
        raise ValueError(f"需要恰好 {config.SHIFTS_PER_ROUND} 名成员，当前 {n} 人")
    shifts: list[tuple[int, int]] = []
    for k in range(n):
        i1 = (2 * k) % n
        i2 = (2 * k + 1) % n
        shifts.append((member_ids[i1], member_ids[i2]))
    return shifts


def avoid_pair_sets(conn: sqlite3.Connection) -> list[frozenset[int]]:
    mapping = name_to_id(conn)
    result: list[frozenset[int]] = []
    for a, b in config.AVOID_PAIRS:
        if a in mapping and b in mapping:
            result.append(frozenset((mapping[a], mapping[b])))
    return result


def validate_shift_sequence(
    shifts: list[tuple[int, int]],
    previous_last: tuple[int, int] | None = None,
    avoid_sets: list[frozenset[int]] | None = None,
) -> tuple[bool, str]:
    if len(shifts) != config.SHIFTS_PER_ROUND:
        return False, "班次数必须为 7"

    counts: dict[int, int] = {}
    for i, (a, b) in enumerate(shifts):
        if a == b:
            return False, f"第 {i + 1} 班两人不能相同"
        if avoid_sets and frozenset((a, b)) in avoid_sets:
            return False, f"第 {i + 1} 班含需分开的搭档"
        counts[a] = counts.get(a, 0) + 1
        counts[b] = counts.get(b, 0) + 1
        if i > 0 and set(shifts[i - 1]) & {a, b}:
            return False, f"第 {i} 班与第 {i + 1} 班有人连续上岗"
        if previous_last is not None and i == 0 and set(previous_last) & {a, b}:
            return False, "与上一轮末班有人连续上岗"

    if sorted(counts.values()) != [config.SHIFTS_PER_MEMBER] * config.SHIFTS_PER_ROUND:
        return False, "每人每轮必须恰好上 2 班"
    return True, ""


def load_preferences(conn: sqlite3.Connection) -> dict[int, dict[str, Any]]:
    rows = conn.execute("SELECT * FROM preferences").fetchall()
    result: dict[int, dict[str, Any]] = {}
    for row in rows:
        partners = set()
        if row["partner1_id"]:
            partners.add(row["partner1_id"])
        if row["partner2_id"]:
            partners.add(row["partner2_id"])
        result[row["member_id"]] = {
            "prefer_any": bool(row["prefer_any"]),
            "partners": partners,
        }
    return result


def preference_score(
    shifts: list[tuple[int, int]],
    prefs: dict[int, dict[str, Any]],
) -> int:
    score = 0
    for a, b in shifts:
        pa = prefs.get(a, {"prefer_any": True, "partners": set()})
        pb = prefs.get(b, {"prefer_any": True, "partners": set()})
        a_wants = (not pa["prefer_any"]) and (b in pa["partners"])
        b_wants = (not pb["prefer_any"]) and (a in pb["partners"])
        if a_wants and b_wants:
            score += 3
        elif a_wants or b_wants:
            score += 1
    return score


def generate_schedule_with_previous(
    conn: sqlite3.Connection,
    previous_last: tuple[int, int] | None,
    prefer_order: list[int] | None = None,
) -> tuple[list[tuple[int, int]], dict[str, Any]]:
    members = ordered_members(conn)
    ids = [m["id"] for m in members]
    prefs = load_preferences(conn)
    avoid_sets = avoid_pair_sets(conn)

    best: list[tuple[int, int]] | None = None
    best_score = -1
    best_order: list[int] | None = None
    valid = 0

    candidates: list[list[int]] = []
    if prefer_order:
        candidates.append(prefer_order)
    # 旋转与反转提供多样轮次；再穷举补全
    for r in range(len(ids)):
        candidates.append(ids[r:] + ids[:r])
        rev = list(reversed(ids))
        candidates.append(rev[r:] + rev[:r])

    seen: set[tuple[int, ...]] = set()
    for order in candidates:
        key = tuple(order)
        if key in seen:
            continue
        seen.add(key)
        shifts = build_shifts_from_order(order)
        ok, _ = validate_shift_sequence(shifts, previous_last, avoid_sets)
        if not ok:
            continue
        valid += 1
        score = preference_score(shifts, prefs)
        # 轻微偏好「与 prefer_order 接近」
        if prefer_order and order == prefer_order:
            score += 10
        if score > best_score:
            best_score = score
            best = shifts
            best_order = order

    if best is None:
        for order in itertools.permutations(ids):
            shifts = build_shifts_from_order(list(order))
            ok, _ = validate_shift_sequence(shifts, previous_last, avoid_sets)
            if not ok:
                continue
            valid += 1
            score = preference_score(shifts, prefs)
            if score > best_score:
                best_score = score
                best = shifts
                best_order = list(order)

    if best is None:
        for order in itertools.permutations(ids):
            shifts = build_shifts_from_order(list(order))
            ok, _ = validate_shift_sequence(shifts, None, avoid_sets)
            if not ok:
                continue
            score = preference_score(shifts, prefs)
            if score > best_score:
                best_score = score
                best = shifts
                best_order = list(order)
                valid += 1
        if best is None:
            raise ValueError("无法生成满足规则的班表（含需分开的搭档约束）")

    return best, {
        "score": best_score,
        "valid": valid,
        "order_ids": best_order,
        "previous_last": previous_last,
        "cross_round_relaxed": previous_last is not None
        and not validate_shift_sequence(best, previous_last, avoid_sets)[0],
    }


def insert_round(
    conn: sqlite3.Connection,
    round_number: int,
    shifts: list[tuple[int, int]],
    status: str = "published",
) -> int:
    now = utc_now()
    cur = conn.execute(
        """
        INSERT INTO rounds (round_number, status, created_at, published_at)
        VALUES (?, ?, ?, ?)
        """,
        (round_number, status, now, now if status == "published" else None),
    )
    round_id = cur.lastrowid
    for idx, (m1, m2) in enumerate(shifts, start=1):
        conn.execute(
            """
            INSERT INTO shifts (round_id, shift_number, member1_id, member2_id, status)
            VALUES (?, ?, ?, ?, 'pending')
            """,
            (round_id, idx, m1, m2),
        )
    return int(round_id)


def bootstrap_schedule(conn: sqlite3.Connection) -> dict[str, Any]:
    """初始化默认班表：吴劲锐+王鹏超、韩旭+卢新福已洗；当前崔颖璇+申亚杰；预排 14 轮。"""
    history_log.ensure_history_tables(conn)
    conn.execute("DELETE FROM swap_records")
    conn.execute("DELETE FROM shifts")
    conn.execute("DELETE FROM rounds")
    conn.execute("DELETE FROM action_log")

    mapping = name_to_id(conn)
    missing = [m["name"] for m in config.MEMBERS if m["name"] not in mapping]
    if missing:
        raise ValueError(f"名单缺失：{missing}")

    base_order = [mapping[m["name"]] for m in config.MEMBERS]
    round1_shifts = build_shifts_from_order(base_order)
    ok, msg = validate_shift_sequence(round1_shifts, None)
    if not ok:
        raise ValueError(msg)

    rid1 = insert_round(conn, 1, round1_shifts, "published")

    for item in config.INITIAL_COMPLETED:
        conn.execute(
            """
            UPDATE shifts
            SET status = 'completed', completed_at = ?, completed_by = member1_id
            WHERE round_id = ? AND shift_number = ?
            """,
            (item["completed_at"], rid1, item["shift_number"]),
        )

    # 后续班次尽量拆开刘渝凡 / 吴劲锐
    separate_avoid_pairs_in_round(conn, rid1)

    last = conn.execute(
        """
        SELECT member1_id, member2_id FROM shifts
        WHERE round_id = ? AND shift_number = ?
        """,
        (rid1, config.SHIFTS_PER_ROUND),
    ).fetchone()
    previous_last = (last["member1_id"], last["member2_id"])

    created = [1]
    for round_number in range(2, config.TOTAL_ROUNDS + 1):
        rotate = (round_number - 1) % 7
        prefer = base_order[rotate:] + base_order[:rotate]
        if round_number > 7:
            prefer = list(reversed(prefer))
        shifts, _meta = generate_schedule_with_previous(conn, previous_last, prefer)
        insert_round(conn, round_number, shifts, "published")
        previous_last = shifts[-1]
        created.append(round_number)

    history_log.save_named_snapshot(conn, "default")
    history_log.log_action(
        conn,
        "init",
        "初始化默认班表：吴劲锐+王鹏超、韩旭+卢新福已洗；当前崔颖璇+申亚杰；已预排 14 轮",
        {},
    )
    conn.execute(
        "INSERT OR REPLACE INTO meta (key, value) VALUES ('bootstrapped', ?)",
        (utc_now(),),
    )
    conn.execute(
        "INSERT OR REPLACE INTO meta (key, value) VALUES ('avoid_liu_wu_v1', ?)",
        (utc_now(),),
    )
    conn.execute(
        "INSERT OR REPLACE INTO meta (key, value) VALUES ('default_v3_two_done', ?)",
        (utc_now(),),
    )
    return {"rounds": created, "round1_id": rid1}


def ensure_schedule_ready(conn: sqlite3.Connection) -> None:
    history_log.ensure_history_tables(conn)
    count = conn.execute("SELECT COUNT(*) AS c FROM rounds").fetchone()["c"]
    if count == 0:
        bootstrap_schedule(conn)
        migrate_to_single_shift_mode(conn)
        return

    # 升级到最新默认事实进度，并刷新可恢复的默认快照
    flag = conn.execute(
        "SELECT value FROM meta WHERE key = 'default_v3_two_done'"
    ).fetchone()
    if not flag:
        bootstrap_schedule(conn)

    migrate_to_single_shift_mode(conn)

    if not history_log.load_named_snapshot(conn, "default"):
        history_log.save_named_snapshot(conn, "default")


def migrate_to_single_shift_mode(conn: sqlite3.Connection) -> None:
    """洗玻璃改为只保留一班待洗：删掉预排的后续 pending，完成后即时生成下一班。"""
    history_log.ensure_history_tables(conn)
    flag = conn.execute(
        "SELECT value FROM meta WHERE key = 'glass_single_shift_v1'"
    ).fetchone()
    current = get_current_pending_shift(conn)
    if current:
        conn.execute(
            "DELETE FROM shifts WHERE status = 'pending' AND id <> ?",
            (current["id"],),
        )
    else:
        conn.execute("DELETE FROM shifts WHERE status = 'pending'")
        # 若没有待洗班，根据已完成历史补一班
        last = conn.execute(
            """
            SELECT s.member1_id, s.member2_id, s.round_id, s.shift_number
            FROM shifts s
            JOIN rounds r ON r.id = s.round_id
            WHERE s.status = 'completed'
            ORDER BY r.round_number DESC, s.shift_number DESC
            LIMIT 1
            """
        ).fetchone()
        if last:
            append_next_pending_shift(
                conn,
                round_id=int(last["round_id"]),
                previous=(int(last["member1_id"]), int(last["member2_id"])),
                after_shift_number=int(last["shift_number"]),
            )
        else:
            # 空库兜底：从标准模板取第 1 班
            mapping = name_to_id(conn)
            base_order = [mapping[m["name"]] for m in config.MEMBERS]
            first = build_shifts_from_order(base_order)[0]
            now = utc_now()
            cur = conn.execute(
                """
                INSERT INTO rounds (round_number, status, created_at, published_at)
                VALUES (1, 'published', ?, ?)
                """,
                (now, now),
            )
            rid = int(cur.lastrowid)
            conn.execute(
                """
                INSERT INTO shifts (round_id, shift_number, member1_id, member2_id, status)
                VALUES (?, 1, ?, ?, 'pending')
                """,
                (rid, first[0], first[1]),
            )

    # 删除已无任何班次的空轮，并刷新轮次状态
    conn.execute(
        """
        DELETE FROM rounds
        WHERE id NOT IN (SELECT DISTINCT round_id FROM shifts)
        """
    )
    for r in conn.execute("SELECT id FROM rounds").fetchall():
        pending = conn.execute(
            "SELECT COUNT(*) AS c FROM shifts WHERE round_id = ? AND status = 'pending'",
            (r["id"],),
        ).fetchone()["c"]
        conn.execute(
            "UPDATE rounds SET status = ? WHERE id = ?",
            ("published" if pending else "completed", r["id"]),
        )

    if not flag:
        history_log.save_named_snapshot(conn, "default")
    conn.execute(
        "INSERT OR REPLACE INTO meta (key, value) VALUES ('glass_single_shift_v1', ?)",
        (utc_now(),),
    )


def completion_count_map(conn: sqlite3.Connection) -> dict[int, int]:
    counts = {m["id"]: 0 for m in ordered_members(conn)}
    rows = conn.execute(
        """
        SELECT member1_id, member2_id FROM shifts WHERE status = 'completed'
        """
    ).fetchall()
    for row in rows:
        counts[row["member1_id"]] = counts.get(row["member1_id"], 0) + 1
        counts[row["member2_id"]] = counts.get(row["member2_id"], 0) + 1
    return counts


def propose_next_pair(
    conn: sqlite3.Connection,
    previous: tuple[int, int] | None,
) -> tuple[int, int]:
    """按完成次数少者优先，避开连续上岗与固定避开搭档，挑下一班两人。"""
    members = ordered_members(conn)
    ids = [m["id"] for m in members]
    counts = completion_count_map(conn)
    avoid_sets = avoid_pair_sets(conn)
    prefs = load_preferences(conn)
    excluded = set(previous or ())

    candidates = [i for i in ids if i not in excluded] or list(ids)
    ranked = sorted(candidates, key=lambda i: (counts.get(i, 0), ids.index(i)))

    best: tuple[int, int] | None = None
    best_key: tuple[Any, ...] | None = None
    for a, b in itertools.combinations(ranked, 2):
        if avoid_sets and frozenset((a, b)) in avoid_sets:
            continue
        if previous and ({a, b} & set(previous)):
            # 已在 excluded 过滤，这里兜底
            continue
        load = counts.get(a, 0) + counts.get(b, 0)
        score = preference_score([(a, b)], prefs)
        # load 越小越好，偏好分越大越好
        key = (load, -score, min(ids.index(a), ids.index(b)), max(ids.index(a), ids.index(b)))
        if best is None or key < best_key:  # type: ignore[operator]
            best = (a, b)
            best_key = key

    if best is None:
        # 极端兜底：允许与上一班重叠以外的任意两人
        for a, b in itertools.combinations(ids, 2):
            if avoid_sets and frozenset((a, b)) in avoid_sets:
                continue
            return (a, b)
        return (ids[0], ids[1])
    return best


def append_next_pending_shift(
    conn: sqlite3.Connection,
    *,
    round_id: int,
    previous: tuple[int, int] | None,
    after_shift_number: int,
) -> dict[str, Any]:
    """在指定轮次追加唯一的下一班 pending。"""
    # 保证整库最多一班 pending
    conn.execute("DELETE FROM shifts WHERE status = 'pending'")
    m1, m2 = propose_next_pair(conn, previous)
    next_no = after_shift_number + 1
    cur = conn.execute(
        """
        INSERT INTO shifts (round_id, shift_number, member1_id, member2_id, status)
        VALUES (?, ?, ?, ?, 'pending')
        """,
        (round_id, next_no, m1, m2),
    )
    conn.execute(
        "UPDATE rounds SET status = 'published' WHERE id = ?",
        (round_id,),
    )
    row = conn.execute("SELECT * FROM shifts WHERE id = ?", (cur.lastrowid,)).fetchone()
    enriched = get_current_pending_shift(conn)
    return enriched or dict(row)


def get_round(conn: sqlite3.Connection, round_id: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM rounds WHERE id = ?", (round_id,)).fetchone()


def get_shifts_for_round(conn: sqlite3.Connection, round_id: int) -> list[sqlite3.Row]:
    return conn.execute(
        """
        SELECT s.*,
               m1.name AS member1_name, m1.code AS member1_code,
               m2.name AS member2_name, m2.code AS member2_code
        FROM shifts s
        JOIN members m1 ON m1.id = s.member1_id
        JOIN members m2 ON m2.id = s.member2_id
        WHERE s.round_id = ?
        ORDER BY s.shift_number
        """,
        (round_id,),
    ).fetchall()


def get_current_pending_shift(conn: sqlite3.Connection) -> dict[str, Any] | None:
    row = conn.execute(
        """
        SELECT s.*, r.round_number, r.id AS round_id,
               m1.name AS member1_name, m1.code AS member1_code,
               m2.name AS member2_name, m2.code AS member2_code
        FROM rounds r
        JOIN shifts s ON s.round_id = r.id
        JOIN members m1 ON m1.id = s.member1_id
        JOIN members m2 ON m2.id = s.member2_id
        WHERE r.status = 'published' AND s.status = 'pending'
        ORDER BY r.round_number ASC, s.shift_number ASC
        LIMIT 1
        """
    ).fetchone()
    return dict(row) if row else None


def get_adjacent_shifts(conn: sqlite3.Connection, current: dict[str, Any] | None) -> dict[str, Any]:
    """单班模式：下次仅为预览（未入库），上次为最近完成。"""
    result: dict[str, Any] = {"previous": None, "next": None, "waiting_next_round": False}
    prev = conn.execute(
        """
        SELECT s.*, r.round_number,
               m1.name AS member1_name, m2.name AS member2_name
        FROM shifts s
        JOIN rounds r ON r.id = s.round_id
        JOIN members m1 ON m1.id = s.member1_id
        JOIN members m2 ON m2.id = s.member2_id
        WHERE s.status = 'completed'
        ORDER BY r.round_number DESC, s.shift_number DESC
        LIMIT 1
        """
    ).fetchone()
    result["previous"] = dict(prev) if prev else None

    if current:
        preview_pair = propose_next_pair(
            conn,
            (current["member1_id"], current["member2_id"]),
        )
        names = member_map(conn)
        result["next"] = {
            "member1_id": preview_pair[0],
            "member2_id": preview_pair[1],
            "member1_name": names[preview_pair[0]]["name"],
            "member2_name": names[preview_pair[1]]["name"],
            "shift_number": int(current["shift_number"]) + 1,
            "round_number": current.get("round_number", 1),
            "is_preview": True,
        }
    elif not result["previous"]:
        result["waiting_next_round"] = True
    return result


def round_progress_board(conn: sqlite3.Connection, round_id: int) -> list[dict[str, Any]]:
    board = []
    for m in ordered_members(conn):
        prog = member_progress_in_round(conn, m["id"], round_id)
        board.append({"id": m["id"], "name": m["name"], **prog})
    return board


def member_progress_in_round(conn: sqlite3.Connection, member_id: int, round_id: int) -> dict[str, int]:
    total = conn.execute(
        """
        SELECT COUNT(*) AS c FROM shifts
        WHERE round_id = ? AND (member1_id = ? OR member2_id = ?)
        """,
        (round_id, member_id, member_id),
    ).fetchone()["c"]
    done = conn.execute(
        """
        SELECT COUNT(*) AS c FROM shifts
        WHERE round_id = ? AND status = 'completed'
          AND (member1_id = ? OR member2_id = ?)
        """,
        (round_id, member_id, member_id),
    ).fetchone()["c"]
    return {"done": done, "total": total}


def complete_current_shift(
    conn: sqlite3.Connection,
    actor_id: int | None = None,
    shift_id: int | None = None,
) -> dict[str, Any]:
    """完成本次：开放确认，按班次 ID 幂等，并发最多记一次。"""
    if shift_id is not None:
        row = conn.execute("SELECT * FROM shifts WHERE id = ?", (shift_id,)).fetchone()
        if not row:
            return {"ok": False, "error": "班次不存在", "code": "not_found"}
    else:
        current = get_current_pending_shift(conn)
        if not current:
            return {"ok": False, "error": "当前没有待洗班次", "code": "no_pending"}
        row = conn.execute("SELECT * FROM shifts WHERE id = ?", (current["id"],)).fetchone()

    if row["status"] == "completed":
        return {
            "ok": True,
            "already_done": True,
            "message": "该班已完成，未重复记账",
            "shift_id": row["id"],
        }

    current = get_current_pending_shift(conn)
    if not current or current["id"] != row["id"]:
        latest = conn.execute("SELECT * FROM shifts WHERE id = ?", (row["id"],)).fetchone()
        if latest["status"] == "completed":
            return {
                "ok": True,
                "already_done": True,
                "message": "该班已完成，未重复记账",
                "shift_id": latest["id"],
            }
        return {
            "ok": False,
            "error": "班表已更新，请刷新后再确认当前班",
            "code": "stale",
        }

    confirmer = actor_id
    if confirmer is None:
        confirmer = row["member1_id"]

    now = utc_now()
    conn.execute(
        """
        UPDATE shifts
        SET status = 'completed', completed_at = ?, completed_by = ?
        WHERE id = ? AND status = 'pending'
        """,
        (now, confirmer, row["id"]),
    )
    changed = conn.execute("SELECT changes() AS c").fetchone()["c"]
    if changed == 0:
        return {
            "ok": True,
            "already_done": True,
            "message": "该班已完成，未重复记账",
            "shift_id": row["id"],
        }

    # 单班模式：完成后立刻生成下一班
    next_shift = append_next_pending_shift(
        conn,
        round_id=int(row["round_id"]),
        previous=(int(row["member1_id"]), int(row["member2_id"])),
        after_shift_number=int(row["shift_number"]),
    )

    round_row = get_round(conn, row["round_id"])
    round_number = round_row["round_number"] if round_row else 0
    names = member_map(conn)
    pair = f"{names[row['member1_id']]['name']} · {names[row['member2_id']]['name']}"
    history_log.log_action(
        conn,
        "complete",
        f"完成本次：第 {row['shift_number']} 班（{pair}）",
        {
            "shift_id": row["id"],
            "round_id": row["round_id"],
            "round_number": round_number,
            "shift_number": row["shift_number"],
            "round_was_completed": False,
            "member1_id": row["member1_id"],
            "member2_id": row["member2_id"],
            "created_next_shift_id": next_shift.get("id"),
        },
    )
    return {
        "ok": True,
        "already_done": False,
        "message": "已记录完成本次，已更新下一班",
        "shift_id": row["id"],
        "next_shift": next_shift,
        "round_completed": False,
    }


def find_member_pending_shift(
    conn: sqlite3.Connection, round_id: int, member_id: int
) -> sqlite3.Row | None:
    return conn.execute(
        """
        SELECT * FROM shifts
        WHERE round_id = ?
          AND status = 'pending'
          AND (member1_id = ? OR member2_id = ?)
        ORDER BY shift_number ASC
        LIMIT 1
        """,
        (round_id, member_id, member_id),
    ).fetchone()


def apply_person_swap(
    conn: sqlite3.Connection,
    leave_member_id: int,
    enter_member_id: int,
    *,
    require_current_shift: bool = True,
    record: bool = True,
) -> dict[str, Any]:
    """单班模式调班：当前班换人，原搭档继续留下。"""
    if leave_member_id == enter_member_id:
        return {"ok": False, "error": "请选择两个不同的人"}

    current = get_current_pending_shift(conn)
    if not current:
        return {"ok": False, "error": "当前没有待洗班次"}

    if leave_member_id not in (current["member1_id"], current["member2_id"]):
        return {"ok": False, "error": "只能调当前这一班的人"}
    if enter_member_id in (current["member1_id"], current["member2_id"]):
        return {"ok": False, "error": "换上来的人已在当前班"}

    avoid_sets = avoid_pair_sets(conn)
    before = (current["member1_id"], current["member2_id"])
    if leave_member_id == current["member1_id"]:
        after = (enter_member_id, current["member2_id"])
    else:
        after = (current["member1_id"], enter_member_id)

    if avoid_sets and frozenset(after) in avoid_sets:
        return {"ok": False, "error": "调班后含需分开的搭档，请换其他人"}

    # 与上一班尽量不连续
    prev = conn.execute(
        """
        SELECT member1_id, member2_id FROM shifts
        WHERE status = 'completed'
        ORDER BY id DESC
        LIMIT 1
        """
    ).fetchone()
    if prev and set((prev["member1_id"], prev["member2_id"])) & set(after):
        return {"ok": False, "error": "调班后与上一班有人连续上岗，请换其他人"}

    conn.execute(
        """
        UPDATE shifts SET member1_id = ?, member2_id = ?
        WHERE id = ? AND status = 'pending'
        """,
        (after[0], after[1], current["id"]),
    )

    names = member_map(conn)
    leave_name = names[leave_member_id]["name"]
    enter_name = names[enter_member_id]["name"]
    before_label = pair_label(conn, before[0], before[1])
    after_label = pair_label(conn, after[0], after[1])

    if record:
        conn.execute(
            """
            INSERT INTO swap_records
                (round_id, shift_a_number, shift_b_number, before_a, before_b,
                 after_a, after_b, participants, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                current["round_id"],
                current["shift_number"],
                current["shift_number"],
                before_label,
                before_label,
                after_label,
                after_label,
                f"{leave_name} → {enter_name}（单班换人，搭档继续）",
                utc_now(),
            ),
        )
        history_log.log_action(
            conn,
            "swap",
            f"调班：{leave_name} → {enter_name}（搭档继续）",
            {
                "round_id": current["round_id"],
                "shift_a_number": current["shift_number"],
                "shift_b_number": current["shift_number"],
                "before_a": list(before),
                "before_b": list(before),
                "after_a": list(after),
                "after_b": list(after),
                "single_shift": True,
                "leave_name": leave_name,
                "enter_name": enter_name,
            },
        )
    return {
        "ok": True,
        "message": f"调班已生效：{leave_name} 换成 {enter_name}。现为 {after_label}",
        "after_a": after_label,
        "after_b": after_label,
    }


def completion_stats(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    stats = []
    for m in ordered_members(conn):
        total = conn.execute(
            """
            SELECT COUNT(*) AS c FROM shifts
            WHERE status = 'completed'
              AND (member1_id = ? OR member2_id = ?)
            """,
            (m["id"], m["id"]),
        ).fetchone()["c"]
        stats.append(
            {
                "id": m["id"],
                "code": m["code"],
                "name": m["name"],
                "completed_count": total,
            }
        )
    return stats


def history_payload(conn: sqlite3.Connection) -> dict[str, Any]:
    history_log.ensure_history_tables(conn)
    completed = conn.execute(
        """
        SELECT s.*, r.round_number,
               m1.name AS member1_name, m2.name AS member2_name,
               actor.name AS completed_by_name
        FROM shifts s
        JOIN rounds r ON r.id = s.round_id
        JOIN members m1 ON m1.id = s.member1_id
        JOIN members m2 ON m2.id = s.member2_id
        LEFT JOIN members actor ON actor.id = s.completed_by
        WHERE s.status = 'completed'
        ORDER BY r.round_number DESC, s.shift_number DESC
        """
    ).fetchall()
    swaps = conn.execute(
        """
        SELECT sr.*, r.round_number
        FROM swap_records sr
        JOIN rounds r ON r.id = sr.round_id
        ORDER BY sr.created_at DESC, sr.id DESC
        """
    ).fetchall()
    return {
        "completions": [dict(x) for x in completed],
        "swaps": [dict(x) for x in swaps],
        "stats": completion_stats(conn),
        "actions": history_log.list_actions(conn, limit=80),
        "can_undo": history_log.latest_undoable(conn) is not None,
    }


def swap_form_options(conn: sqlite3.Connection) -> dict[str, Any]:
    """单班调班：调走=当前班两人；换上=其余五人。"""
    current = get_current_pending_shift(conn)
    if not current:
        return {"leave_options": [], "enter_options": [], "current": None}
    leave_options = [
        {"member_id": current["member1_id"], "name": current["member1_name"]},
        {"member_id": current["member2_id"], "name": current["member2_name"]},
    ]
    on_duty = {current["member1_id"], current["member2_id"]}
    enter_options = [
        {"member_id": m["id"], "name": m["name"]}
        for m in ordered_members(conn)
        if m["id"] not in on_duty
    ]
    return {
        "leave_options": leave_options,
        "enter_options": enter_options,
        "current": current,
    }


def list_glass_timeline(conn: sqlite3.Connection, limit: int = 30) -> list[dict[str, Any]]:
    """洗玻璃时间线：当前待洗 + 最近完成（新在前）。"""
    rows = conn.execute(
        """
        SELECT s.*, r.round_number,
               m1.name AS member1_name, m2.name AS member2_name
        FROM shifts s
        JOIN rounds r ON r.id = s.round_id
        JOIN members m1 ON m1.id = s.member1_id
        JOIN members m2 ON m2.id = s.member2_id
        ORDER BY
          CASE WHEN s.status = 'pending' THEN 0 ELSE 1 END,
          r.round_number DESC,
          s.shift_number DESC
        LIMIT ?
        """,
        (limit,),
    ).fetchall()
    return [dict(r) for r in rows]


def regenerate_future_rounds(conn: sqlite3.Connection, from_round: int = 2) -> dict[str, Any]:
    """保留当前进度，按避开搭档约束重排后续轮次。"""
    round1 = conn.execute(
        "SELECT * FROM rounds WHERE round_number = 1"
    ).fetchone()
    if not round1:
        return bootstrap_schedule(conn)

    # 删除后续轮及关联
    future_ids = [
        r["id"]
        for r in conn.execute(
            "SELECT id FROM rounds WHERE round_number >= ?",
            (from_round,),
        ).fetchall()
    ]
    for rid in future_ids:
        conn.execute("DELETE FROM swap_records WHERE round_id = ?", (rid,))
        conn.execute("DELETE FROM shifts WHERE round_id = ?", (rid,))
        conn.execute("DELETE FROM rounds WHERE id = ?", (rid,))

    last = conn.execute(
        """
        SELECT member1_id, member2_id FROM shifts
        WHERE round_id = ? AND shift_number = ?
        """,
        (round1["id"], config.SHIFTS_PER_ROUND),
    ).fetchone()
    previous_last = (last["member1_id"], last["member2_id"]) if last else None

    base_order = [name_to_id(conn)[m["name"]] for m in config.MEMBERS]
    created = []
    for round_number in range(from_round, config.TOTAL_ROUNDS + 1):
        rotate = (round_number - 1) % 7
        prefer = base_order[rotate:] + base_order[:rotate]
        if round_number > 7:
            prefer = list(reversed(prefer))
        shifts, _meta = generate_schedule_with_previous(conn, previous_last, prefer)
        insert_round(conn, round_number, shifts, "published")
        previous_last = shifts[-1]
        created.append(round_number)
    return {"rounds": created}


def separate_avoid_pairs_in_round(conn: sqlite3.Connection, round_id: int) -> int:
    """尽量拆开本轮未完成班次中需避开的搭档。"""
    avoid_sets = avoid_pair_sets(conn)
    if not avoid_sets:
        return 0
    fixed = 0
    pending = [
        dict(s)
        for s in get_shifts_for_round(conn, round_id)
        if s["status"] == "pending"
    ]
    for shift in pending:
        pair = frozenset((shift["member1_id"], shift["member2_id"]))
        if pair not in avoid_sets:
            continue
        leave_id = shift["member1_id"]
        # 只与更后面的未完成班次对调，避免改动当前最近班
        candidates = []
        for other in pending:
            if other["shift_number"] <= shift["shift_number"]:
                continue
            candidates.extend([other["member1_id"], other["member2_id"]])
        for enter_id in candidates:
            if enter_id == leave_id or enter_id in pair:
                continue
            result = _force_swap_between_shifts(
                conn, round_id, leave_id, enter_id, shift["shift_number"]
            )
            if result.get("ok"):
                fixed += 1
                break
    return fixed


def _force_swap_between_shifts(
    conn: sqlite3.Connection,
    round_id: int,
    leave_member_id: int,
    enter_member_id: int,
    leave_shift_number: int,
) -> dict[str, Any]:
    sa = conn.execute(
        """
        SELECT * FROM shifts
        WHERE round_id = ? AND shift_number = ? AND status = 'pending'
        """,
        (round_id, leave_shift_number),
    ).fetchone()
    sb = find_member_pending_shift(conn, round_id, enter_member_id)
    if not sa or not sb or sa["id"] == sb["id"]:
        return {"ok": False}
    if leave_member_id not in (sa["member1_id"], sa["member2_id"]):
        return {"ok": False}

    all_shifts = get_shifts_for_round(conn, round_id)
    sequence = [(s["member1_id"], s["member2_id"]) for s in all_shifts]
    ia = sa["shift_number"] - 1
    ib = sb["shift_number"] - 1

    def replace_person(pair: tuple[int, int], old: int, new: int) -> tuple[int, int]:
        a, b = pair
        if a == old:
            return (new, b)
        if b == old:
            return (a, new)
        raise ValueError("no")

    try:
        sequence[ia] = replace_person(sequence[ia], leave_member_id, enter_member_id)
        sequence[ib] = replace_person(sequence[ib], enter_member_id, leave_member_id)
    except ValueError:
        return {"ok": False}

    ok, _ = validate_shift_sequence(sequence, None, avoid_pair_sets(conn))
    if not ok:
        return {"ok": False}

    conn.execute(
        "UPDATE shifts SET member1_id = ?, member2_id = ? WHERE round_id = ? AND shift_number = ?",
        (sequence[ia][0], sequence[ia][1], round_id, sa["shift_number"]),
    )
    conn.execute(
        "UPDATE shifts SET member1_id = ?, member2_id = ? WHERE round_id = ? AND shift_number = ?",
        (sequence[ib][0], sequence[ib][1], round_id, sb["shift_number"]),
    )
    return {"ok": True}
