"""排班生成、完成班次、单人调班。"""
from __future__ import annotations

from collections import Counter
import itertools
import json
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


def all_members(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        """
        SELECT * FROM members
        ORDER BY sort_order ASC, id ASC
        """
    ).fetchall()


def member_map(conn: sqlite3.Connection) -> dict[int, sqlite3.Row]:
    return {row["id"]: row for row in all_members(conn)}


def name_to_id(conn: sqlite3.Connection, *, include_inactive: bool = False) -> dict[str, int]:
    rows = all_members(conn) if include_inactive else ordered_members(conn)
    return {row["name"]: row["id"] for row in rows}


def pair_label(conn: sqlite3.Connection, m1: int, m2: int) -> str:
    names = member_map(conn)
    return f"{names[m1]['name']} + {names[m2]['name']}"


def build_shifts_from_order(member_ids: list[int]) -> list[tuple[int, int]]:
    """按在岗人数 n (n >= 4) 生成一轮 n 班、每人恰好 2 班且相邻班不重人的模板。"""
    n = len(member_ids)
    if n < 4:
        raise ValueError(f"至少需要 4 名在岗成员，当前 {n} 人")
    shifts: list[tuple[int, int]] = []
    if n % 2 == 1:
        # 奇数人（如 7 人）：A+B → C+D → E+F → G+A → B+C → D+E → F+G
        for k in range(n):
            i1 = (2 * k) % n
            i2 = (2 * k + 1) % n
            shifts.append((member_ids[i1], member_ids[i2]))
    else:
        # 偶数人（如 6 人）：A+B → C+D → E+F → B+C → D+E → F+A
        half = n // 2
        for k in range(half):
            shifts.append((member_ids[2 * k], member_ids[2 * k + 1]))
        for k in range(half):
            shifts.append((member_ids[2 * k + 1], member_ids[(2 * k + 2) % n]))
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
    *,
    check_adjacency: bool = True,
    expected_shifts: int | None = None,
    expected_counts: dict[int, int] | None = None,
) -> tuple[bool, str]:
    target = expected_shifts if expected_shifts is not None else len(shifts)
    if target < 4 or len(shifts) != target:
        return False, f"班次数必须为 {target}"

    counts: dict[int, int] = {}
    for i, (a, b) in enumerate(shifts):
        if a == b:
            return False, f"第 {i + 1} 班两人不能相同"
        if avoid_sets and frozenset((a, b)) in avoid_sets:
            return False, f"第 {i + 1} 班含需分开的搭档"
        counts[a] = counts.get(a, 0) + 1
        counts[b] = counts.get(b, 0) + 1
        if check_adjacency and i > 0 and set(shifts[i - 1]) & {a, b}:
            return False, f"第 {i} 班与第 {i + 1} 班有人连续上岗"
        if check_adjacency and previous_last is not None and i == 0 and set(previous_last) & {a, b}:
            return False, "与上一轮末班有人连续上岗"

    if expected_counts is not None:
        actual_nonzero = {m: c for m, c in counts.items() if c > 0}
        expect_nonzero = {m: c for m, c in expected_counts.items() if c > 0}
        if actual_nonzero != expect_nonzero:
            return False, "各成员本轮班次总数不匹配"
    elif sorted(counts.values()) != [config.SHIFTS_PER_MEMBER] * target:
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


def _compute_carryover_targets(
    conn: sqlite3.Connection,
    upto_round: int,
    active_ids: list[int],
) -> dict[int, int]:
    """根据截至 upto_round 轮的累计排班次数，计算下一轮各在岗成员的公平目标班次。"""
    n = len(active_ids)
    targets = {m: config.SHIFTS_PER_MEMBER for m in active_ids}
    if upto_round < 1 or n < 4:
        return targets

    rows = conn.execute(
        """
        SELECT s.member1_id, s.member2_id
        FROM shifts s
        JOIN rounds r ON r.id = s.round_id
        WHERE r.round_number <= ? AND r.status IN ('published', 'completed')
        """,
        (upto_round,),
    ).fetchall()
    active_set = set(active_ids)
    actual: Counter[int] = Counter()
    for row in rows:
        if row["member1_id"] in active_set:
            actual[row["member1_id"]] += 1
        if row["member2_id"] in active_set:
            actual[row["member2_id"]] += 1

    total_slots = sum(actual[m] for m in active_ids)
    if total_slots == 0 or total_slots % n != 0:
        return targets

    baseline = total_slots // n
    delta = {m: actual[m] - baseline for m in active_ids}
    max_per_round = (n + 1) // 2

    # 每次从超额成员减 1 班、给欠班成员加 1 班，确保总班数恒为 n 且单轮不超上限
    while True:
        over = [m for m in active_ids if delta[m] > 0 and targets[m] > 0]
        under = [m for m in active_ids if delta[m] < 0 and targets[m] < max_per_round]
        if not over or not under:
            break
        hi = max(over, key=lambda m: delta[m])
        lo = min(under, key=lambda m: delta[m])
        targets[hi] -= 1
        delta[hi] -= 1
        targets[lo] += 1
        delta[lo] += 1

    return targets


def _generate_custom_count_round(
    conn: sqlite3.Connection,
    target_counts: dict[int, int],
    previous_last: tuple[int, int] | None,
    prefer_order: list[int] | None = None,
) -> list[tuple[int, int]]:
    """按自定义目标班次（如含跨轮补班：1 次 / 3 次）生成无相邻重人的合法一轮班表。"""
    total_shifts = sum(target_counts.values()) // 2
    prefs = load_preferences(conn)
    avoid_sets = avoid_pair_sets(conn)
    avoid_lookup = set(avoid_sets)
    order_rank = {m: i for i, m in enumerate(prefer_order or list(target_counts.keys()))}

    def pair_pref_bonus(u: int, v: int) -> int:
        pa = prefs.get(u, {"prefer_any": True, "partners": set()})
        pb = prefs.get(v, {"prefer_any": True, "partners": set()})
        a_wants = (not pa["prefer_any"]) and (v in pa["partners"])
        b_wants = (not pb["prefer_any"]) and (u in pb["partners"])
        if a_wants and b_wants:
            return 3
        if a_wants or b_wants:
            return 1
        return 0

    def solve(strict_avoid: bool) -> list[tuple[int, int]] | None:
        pool = Counter({m: c for m, c in target_counts.items() if c > 0})
        work: list[tuple[int, int]] = []
        used_pairs: Counter[frozenset[int]] = Counter()
        best_score: tuple[int, int, int] | None = None
        best_seq: list[tuple[int, int]] | None = None
        nodes = 0
        node_limit = 8000

        def backtrack(pos: int, avoid_so_far: int, dup_pairs: int, pref_so_far: int) -> None:
            nonlocal best_score, best_seq, nodes
            if nodes >= node_limit:
                return
            nodes += 1

            rem = total_shifts - pos
            if rem == 0:
                score = (avoid_so_far, dup_pairs, -pref_so_far)
                if best_score is None or score < best_score:
                    best_score = score
                    best_seq = work.copy()
                return

            if max(pool.values(), default=0) > (rem + 1) // 2:
                return
            if best_score is not None:
                if avoid_so_far > best_score[0]:
                    return
                if avoid_so_far == best_score[0] and dup_pairs > best_score[1]:
                    return

            prev_set = set(work[-1]) if work else (set(previous_last) if previous_last else set())
            available = sorted(
                (m for m, c in pool.items() if c > 0 and m not in prev_set),
                key=lambda m: (-pool[m], order_rank.get(m, m)),
            )
            if len(available) < 2:
                return

            candidates = []
            for i_u in range(len(available)):
                u = available[i_u]
                for i_v in range(i_u + 1, len(available)):
                    v = available[i_v]
                    fp = frozenset((u, v))
                    is_avoid = 1 if fp in avoid_lookup else 0
                    if strict_avoid and is_avoid:
                        continue
                    is_dup = 1 if used_pairs[fp] > 0 else 0
                    bonus = pair_pref_bonus(u, v)
                    candidates.append((is_avoid, is_dup, -bonus, -(pool[u] + pool[v]), u, v, fp, bonus))
            candidates.sort()

            for is_avoid, is_dup, _, _, u, v, fp, bonus in candidates:
                next_avoid = avoid_so_far + is_avoid
                next_dup = dup_pairs + is_dup
                if best_score is not None:
                    if next_avoid > best_score[0]:
                        continue
                    if next_avoid == best_score[0] and next_dup > best_score[1]:
                        continue
                pool[u] -= 1
                pool[v] -= 1
                used_pairs[fp] += 1
                work.append((u, v))
                backtrack(pos + 1, next_avoid, next_dup, pref_so_far + bonus)
                work.pop()
                used_pairs[fp] -= 1
                pool[u] += 1
                pool[v] += 1
                if nodes >= node_limit:
                    return

        backtrack(0, 0, 0, 0)
        return best_seq

    res = solve(strict_avoid=True)
    if res is None:
        res = solve(strict_avoid=False)
    if res is None:
        raise ValueError("无法按跨轮补班次数生成满足相邻规则的班表")
    return res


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
        raise ValueError("无法生成满足相邻班次和搭档规则的班表")

    return best, {
        "score": best_score,
        "valid": valid,
        "order_ids": best_order,
        "previous_last": previous_last,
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

    base_order = [m["id"] for m in ordered_members(conn)]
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

    # 后续班次尽量拆开需避开搭档
    separate_avoid_pairs_in_round(conn, rid1)

    last = conn.execute(
        """
        SELECT member1_id, member2_id FROM shifts
        WHERE round_id = ?
        ORDER BY shift_number DESC
        LIMIT 1
        """,
        (rid1,),
    ).fetchone()
    previous_last = (last["member1_id"], last["member2_id"])

    n_active = len(base_order)
    created = [1]
    for round_number in range(2, config.TOTAL_ROUNDS + 1):
        rotate = (round_number - 1) % n_active
        prefer = base_order[rotate:] + base_order[:rotate]
        if round_number > n_active:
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


def restore_full_rounds_if_truncated(conn: sqlite3.Connection) -> bool:
    """若曾被裁成单班、或某轮不足 7 班，重建完整多轮班表并保留已完成事实。"""
    history_log.ensure_history_tables(conn)
    single_flag = conn.execute(
        "SELECT value FROM meta WHERE key = 'glass_single_shift_v1'"
    ).fetchone()
    short = conn.execute(
        """
        SELECT r.id FROM rounds r
        WHERE r.status = 'published'
          AND (
            SELECT COUNT(*) FROM shifts s WHERE s.round_id = r.id
          ) < 4
        LIMIT 1
        """
    ).fetchone()
    if not single_flag and not short:
        return False

    facts = history_log._collect_completed_facts(conn)
    bootstrap_schedule(conn)
    for (round_number, shift_number), fact in facts.items():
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

    for r in conn.execute("SELECT id FROM rounds").fetchall():
        pending = conn.execute(
            """
            SELECT COUNT(*) AS c FROM shifts
            WHERE round_id = ? AND status = 'pending'
            """,
            (r["id"],),
        ).fetchone()["c"]
        conn.execute(
            "UPDATE rounds SET status = ? WHERE id = ?",
            ("published" if pending else "completed", r["id"]),
        )

    conn.execute("DELETE FROM meta WHERE key = 'glass_single_shift_v1'")
    history_log.save_named_snapshot(conn, "default")
    return True


def ensure_schedule_ready(conn: sqlite3.Connection) -> None:
    history_log.ensure_history_tables(conn)
    count = conn.execute("SELECT COUNT(*) AS c FROM rounds").fetchone()["c"]
    if count == 0:
        bootstrap_schedule(conn)
        return

    # 升级到最新默认事实进度，并刷新可恢复的默认快照
    flag = conn.execute(
        "SELECT value FROM meta WHERE key = 'default_v3_two_done'"
    ).fetchone()
    if not flag:
        bootstrap_schedule(conn)
        return

    restore_full_rounds_if_truncated(conn)

    if not history_log.load_named_snapshot(conn, "default"):
        history_log.save_named_snapshot(conn, "default")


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


def has_pending_adjacency_conflict(conn: sqlite3.Connection) -> bool:
    rows = conn.execute(
        """
        SELECT r.round_number, s.shift_number, s.member1_id, s.member2_id, s.status
        FROM shifts s JOIN rounds r ON r.id = s.round_id
        WHERE r.status IN ('published', 'completed')
        ORDER BY r.round_number, s.shift_number
        """
    ).fetchall()
    approved = _approved_glass_overlaps(conn)
    return any(
        "pending" in (before["status"], after["status"])
        and _shared_members(before, after)
        and _overlap_key(before, after) not in approved
        for before, after in zip(rows, rows[1:])
    )


def _shared_members(before, after) -> set[int]:
    return {before["member1_id"], before["member2_id"]} & {after["member1_id"], after["member2_id"]}


def _overlap_key(before, after) -> str:
    """用轮次、班次和成员表示已确认的交接；恢复快照会改变数据库行 ID。"""
    parts = []
    for shift in (before, after):
        a, b = sorted((shift["member1_id"], shift["member2_id"]))
        parts.append(f"{shift['round_number']}:{shift['shift_number']}:{a}:{b}")
    return "|".join(parts)


def _approved_glass_overlaps(conn: sqlite3.Connection) -> set[str]:
    actions = conn.execute(
        "SELECT payload FROM action_log WHERE action_type = 'swap' AND undone = 0"
    )
    return {
        key
        for action in actions
        for key in json.loads(action["payload"]).get("approved_overlaps", [])
    }


def get_adjacent_shifts(conn: sqlite3.Connection, current: dict[str, Any] | None) -> dict[str, Any]:
    result: dict[str, Any] = {"previous": None, "next": None, "waiting_next_round": False}
    if not current:
        last_completed = conn.execute(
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
        result["previous"] = dict(last_completed) if last_completed else None
        future = conn.execute(
            """
            SELECT * FROM rounds
            WHERE status = 'published'
            ORDER BY round_number ASC
            LIMIT 1
            """
        ).fetchone()
        if not future:
            result["waiting_next_round"] = True
        return result

    prev = conn.execute(
        """
        SELECT s.*, r.round_number,
               m1.name AS member1_name, m2.name AS member2_name
        FROM shifts s
        JOIN rounds r ON r.id = s.round_id
        JOIN members m1 ON m1.id = s.member1_id
        JOIN members m2 ON m2.id = s.member2_id
        WHERE s.status = 'completed'
          AND (
            r.round_number < ?
            OR (r.round_number = ? AND s.shift_number < ?)
          )
        ORDER BY r.round_number DESC, s.shift_number DESC
        LIMIT 1
        """,
        (current["round_number"], current["round_number"], current["shift_number"]),
    ).fetchone()
    result["previous"] = dict(prev) if prev else None

    nxt = conn.execute(
        """
        SELECT s.*, r.round_number,
               m1.name AS member1_name, m2.name AS member2_name
        FROM shifts s
        JOIN rounds r ON r.id = s.round_id
        JOIN members m1 ON m1.id = s.member1_id
        JOIN members m2 ON m2.id = s.member2_id
        WHERE r.status = 'published' AND s.status = 'pending'
          AND (
            r.round_number > ?
            OR (r.round_number = ? AND s.shift_number > ?)
          )
        ORDER BY r.round_number ASC, s.shift_number ASC
        LIMIT 1
        """,
        (current["round_number"], current["round_number"], current["shift_number"]),
    ).fetchone()
    if nxt:
        result["next"] = dict(nxt)
    else:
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

    previous = get_adjacent_shifts(conn, current)["previous"]
    if (
        previous
        and _shared_members(previous, current)
        and _overlap_key(previous, current) not in _approved_glass_overlaps(conn)
    ):
        return {"ok": False, "error": "当前班与上一班有人重复，请先调班", "code": "consecutive_shift"}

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

    pending_left = conn.execute(
        """
        SELECT COUNT(*) AS c FROM shifts
        WHERE round_id = ? AND status = 'pending'
        """,
        (row["round_id"],),
    ).fetchone()["c"]
    if pending_left == 0:
        conn.execute(
            "UPDATE rounds SET status = 'completed' WHERE id = ?",
            (row["round_id"],),
        )

    round_row = get_round(conn, row["round_id"])
    round_number = round_row["round_number"] if round_row else 0
    names = member_map(conn)
    pair = f"{names[row['member1_id']]['name']} · {names[row['member2_id']]['name']}"
    history_log.log_action(
        conn,
        "complete",
        f"完成本次：第 {round_number} 轮第 {row['shift_number']} 班（{pair}）",
        {
            "shift_id": row["id"],
            "round_id": row["round_id"],
            "round_number": round_number,
            "shift_number": row["shift_number"],
            "round_was_completed": pending_left == 0,
            "member1_id": row["member1_id"],
            "member2_id": row["member2_id"],
        },
    )
    return {
        "ok": True,
        "already_done": False,
        "message": "已记录完成本次",
        "shift_id": row["id"],
        "round_completed": pending_left == 0,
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


def _replace_person_in_pair(pair: tuple[int, int], old: int, new: int) -> tuple[int, int]:
    a, b = pair
    if a == old:
        return (new, b)
    if b == old:
        return (a, new)
    raise ValueError("成员不在该班")


def _evaluate_glass_sequence(
    all_shifts: list[sqlite3.Row],
    round_number: int,
    prev_round_last: dict[str, Any] | None,
    sequence: list[tuple[int, int]],
    avoid_sets: list[frozenset[int]],
    names: dict[int, sqlite3.Row],
    *,
    expected_counts: dict[int, int] | None = None,
) -> tuple[int, list[str], list[str]] | None:
    if expected_counts is None:
        orig_counts: Counter[int] = Counter()
        for shift in all_shifts:
            orig_counts[shift["member1_id"]] += 1
            orig_counts[shift["member2_id"]] += 1
        expected_counts = dict(orig_counts)
    ok, _ = validate_shift_sequence(
        sequence,
        avoid_sets=None,
        check_adjacency=False,
        expected_counts=expected_counts,
    )
    if not ok:
        return None

    changed_ids = {
        shift["id"]
        for shift, pair in zip(all_shifts, sequence)
        if set((shift["member1_id"], shift["member2_id"])) != set(pair)
    }
    proposed = [
        dict(shift, round_number=round_number, member1_id=a, member2_id=b)
        for shift, (a, b) in zip(all_shifts, sequence)
    ]
    if prev_round_last is not None and all_shifts[0]["id"] in changed_ids:
        proposed.insert(0, prev_round_last)

    overlaps: list[str] = []
    overlap_details: list[str] = []
    for before, after in zip(proposed, proposed[1:]):
        if not changed_ids.intersection((before["id"], after["id"])):
            continue
        shared = _shared_members(before, after)
        if len(shared) > 1:
            return None
        if shared:
            overlaps.append(_overlap_key(before, after))
            person = names[next(iter(shared))]["name"]
            overlap_details.append(
                f"{person}：第 {before['round_number']} 轮第 {before['shift_number']} 班、"
                f"第 {after['round_number']} 轮第 {after['shift_number']} 班"
            )

    avoid_lookup = set(avoid_sets)
    avoid_count = sum(
        1
        for shift, pair in zip(all_shifts, sequence)
        if shift["status"] == "pending" and frozenset(pair) in avoid_lookup
    )
    return avoid_count, overlaps, overlap_details


def _search_glass_repair(
    all_shifts: list[sqlite3.Row],
    round_number: int,
    prev_round_last: dict[str, Any] | None,
    ia: int,
    new_current: tuple[int, int],
    later: list[int],
    leave_id: int,
    enter_id: int,
    avoid_sets: list[frozenset[int]],
    names: dict[int, sqlite3.Row],
    *,
    strict_avoid: bool,
) -> tuple[list[tuple[int, int]], list[str], list[str]] | None:
    avoid_lookup = set(avoid_sets)
    if strict_avoid and frozenset(new_current) in avoid_lookup:
        return None

    orig_pairs = [(s["member1_id"], s["member2_id"]) for s in all_shifts]
    pool: Counter[int] = Counter()
    orig_later_pairs: Counter[frozenset[int]] = Counter()
    for idx in later:
        a, b = orig_pairs[idx]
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
    work = orig_pairs.copy()
    work[ia] = new_current
    prev_last_set = (
        frozenset((prev_round_last["member1_id"], prev_round_last["member2_id"]))
        if prev_round_last is not None
        else None
    )

    best_score: tuple[int, int, int, int] | None = None
    best_result: tuple[list[tuple[int, int]], list[str], list[str]] | None = None

    def backtrack(pos: int, avoid_so_far: int, preserved: int, changed: int) -> None:
        nonlocal best_score, best_result
        rem = len(later) - pos
        if rem == 0:
            evaluated = _evaluate_glass_sequence(
                all_shifts, round_number, prev_round_last, work, avoid_sets, names
            )
            if evaluated is None:
                return
            avoid_count, overlaps, overlap_details = evaluated
            if strict_avoid and avoid_count > 0:
                return
            score = (avoid_count, len(overlaps), -preserved, changed)
            if best_score is None or score < best_score:
                best_score = score
                best_result = (work.copy(), overlaps, overlap_details)
            return

        if max(pool.values(), default=0) > rem:
            return
        if best_score is not None and avoid_so_far > best_score[0]:
            return

        idx = later[pos]
        left_set = (
            frozenset(work[idx - 1])
            if idx > 0
            else prev_last_set
        )
        right_set = (
            frozenset(work[idx + 1])
            if idx + 1 < len(work) and (idx + 1) not in later_set
            else None
        )
        orig_here = frozenset(orig_pairs[idx])
        available = sorted(m for m, c in pool.items() if c > 0)

        for i_u in range(len(available)):
            u = available[i_u]
            for i_v in range(i_u + 1, len(available)):
                v = available[i_v]
                fpair = frozenset((u, v))
                is_avoid = fpair in avoid_lookup
                if strict_avoid and is_avoid:
                    continue
                if left_set is not None and len(fpair & left_set) > 1:
                    continue
                if right_set is not None and len(fpair & right_set) > 1:
                    continue

                next_avoid = avoid_so_far + (1 if is_avoid else 0)
                if best_score is not None and next_avoid > best_score[0]:
                    continue

                pool[u] -= 1
                pool[v] -= 1
                was_orig = orig_later_pairs[fpair] > 0
                if was_orig:
                    orig_later_pairs[fpair] -= 1
                work[idx] = orig_pairs[idx] if fpair == orig_here else (u, v)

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
    return best_result


def _plan_glass_swap(
    all_shifts: list[sqlite3.Row],
    round_number: int,
    prev_round_last: dict[str, Any] | None,
    ia: int,
    leave_id: int,
    enter_id: int,
    avoid_sets: list[frozenset[int]],
    names: dict[int, sqlite3.Row],
) -> tuple[list[tuple[int, int]], int, list[str], list[str]] | None:
    pairs = [(s["member1_id"], s["member2_id"]) for s in all_shifts]
    statuses = [s["status"] for s in all_shifts]
    new_current = _replace_person_in_pair(pairs[ia], leave_id, enter_id)
    later = [i for i in range(len(all_shifts)) if i != ia and statuses[i] == "pending"]
    enter_targets = [i for i in later if enter_id in pairs[i]]
    if not enter_targets:
        return None

    def best_direct(strict_avoid: bool):
        best = None
        for ib in enter_targets:
            if leave_id in pairs[ib]:
                continue
            seq = pairs.copy()
            seq[ia] = new_current
            seq[ib] = _replace_person_in_pair(pairs[ib], enter_id, leave_id)
            evaluated = _evaluate_glass_sequence(
                all_shifts, round_number, prev_round_last, seq, avoid_sets, names
            )
            if evaluated is None:
                continue
            avoid_count, overlaps, overlap_details = evaluated
            if strict_avoid and avoid_count > 0:
                continue
            score = (avoid_count, len(overlaps), ib)
            if best is None or score < best[0]:
                best = (score, seq, ib, overlaps, overlap_details)
        return best

    # 1. 优先直接单人对调（保持其他原搭档且避开需分开的搭档）
    direct = best_direct(strict_avoid=True)
    if direct is not None:
        return direct[1], direct[2], direct[3], direct[4]

    # 2. 尝试重配后续待洗班搭档（尽量保留原搭档，且避开需分开的搭档）
    repaired = _search_glass_repair(
        all_shifts, round_number, prev_round_last, ia, new_current,
        later, leave_id, enter_id, avoid_sets, names, strict_avoid=True,
    )
    if repaired is not None:
        return repaired[0], enter_targets[0], repaired[1], repaired[2]

    # 3. 优先保证调班：放宽需分开搭档限制，仍优先保持原搭档直接对调
    direct_relaxed = best_direct(strict_avoid=False)
    if direct_relaxed is not None:
        return direct_relaxed[1], direct_relaxed[2], direct_relaxed[3], direct_relaxed[4]

    # 4. 放宽需分开搭档限制并重配后续待洗班（尽量保留原搭档）
    repaired_relaxed = _search_glass_repair(
        all_shifts, round_number, prev_round_last, ia, new_current,
        later, leave_id, enter_id, avoid_sets, names, strict_avoid=False,
    )
    if repaired_relaxed is not None:
        return repaired_relaxed[0], enter_targets[0], repaired_relaxed[1], repaired_relaxed[2]

    return None


def apply_person_swap(
    conn: sqlite3.Connection,
    leave_member_id: int,
    enter_member_id: int,
    *,
    require_current_shift: bool = True,
    record: bool = True,
    confirmed_plan: list[str] | None = None,
) -> dict[str, Any]:
    """单人调班：优先保证调班成功，其次尽量保留原有搭档。默认只调最近（当前）班。"""
    if leave_member_id == enter_member_id:
        return {"ok": False, "error": "请选择两个不同的人"}

    current = get_current_pending_shift(conn)
    if not current:
        return {"ok": False, "error": "当前没有进行中的轮次"}

    round_id = current["round_id"]
    if require_current_shift:
        if leave_member_id not in (current["member1_id"], current["member2_id"]):
            return {"ok": False, "error": "只能调当前最近这一班的人"}
        sa = conn.execute(
            "SELECT * FROM shifts WHERE id = ?", (current["id"],)
        ).fetchone()
    else:
        sa = find_member_pending_shift(conn, round_id, leave_member_id)
    if not sa:
        return {"ok": False, "error": "要调走的人不在未完成班次中"}
    if enter_member_id in (sa["member1_id"], sa["member2_id"]):
        return {"ok": False, "error": "两人已在同一班，无需对调"}

    all_shifts = get_shifts_for_round(conn, round_id)
    ia = sa["shift_number"] - 1
    has_in_round_target = any(
        i != ia
        and s["status"] == "pending"
        and enter_member_id in (s["member1_id"], s["member2_id"])
        for i, s in enumerate(all_shifts)
    )

    round_number = current["round_number"]
    prev_round = conn.execute(
        """
        SELECT s.*, r.round_number
        FROM rounds r
        JOIN shifts s ON s.round_id = r.id
        WHERE r.round_number < ? AND r.status IN ('published', 'completed')
        ORDER BY r.round_number DESC, s.shift_number DESC
        LIMIT 1
        """,
        (round_number,),
    ).fetchone()
    prev_round_last = dict(prev_round) if prev_round else None

    names = member_map(conn)
    before_a = (sa["member1_id"], sa["member2_id"])
    is_cross_round = not has_in_round_target

    if is_cross_round:
        sequence = [(s["member1_id"], s["member2_id"]) for s in all_shifts]
        sequence[ia] = _replace_person_in_pair(before_a, leave_member_id, enter_member_id)
        expected_counts: Counter[int] = Counter()
        for shift in all_shifts:
            expected_counts[shift["member1_id"]] += 1
            expected_counts[shift["member2_id"]] += 1
        expected_counts[leave_member_id] -= 1
        expected_counts[enter_member_id] += 1
        evaluated = _evaluate_glass_sequence(
            all_shifts,
            round_number,
            prev_round_last,
            sequence,
            avoid_pair_sets(conn),
            names,
            expected_counts=dict(expected_counts),
        )
        if evaluated is None:
            return {"ok": False, "error": "调班后无法形成有效排班，当前班继续待办"}
        _avoid_count, overlaps, overlap_details = evaluated
        ib = None
        sb = None
        before_b = None
    else:
        planned = _plan_glass_swap(
            all_shifts,
            round_number,
            prev_round_last,
            ia,
            leave_member_id,
            enter_member_id,
            avoid_pair_sets(conn),
            names,
        )
        if planned is None:
            return {"ok": False, "error": "调班后无法形成有效排班，当前班继续待办"}
        sequence, ib, overlaps, overlap_details = planned
        sb = all_shifts[ib]
        before_b = (sb["member1_id"], sb["member2_id"])

    changes = []
    for shift, pair in zip(all_shifts, sequence):
        before = (shift["member1_id"], shift["member2_id"])
        if set(before) == set(pair):
            continue
        changes.append(
            {
                "shift_number": shift["shift_number"],
                "before": list(before),
                "after": list(pair),
            }
        )

    plan_target = sb["id"] if sb is not None else "next"
    plan = [f"{sa['id']}:{plan_target}:{changes}", *overlaps]
    if confirmed_plan is not None and (not overlaps or plan != confirmed_plan or not record):
        return {"ok": False, "error": "班表已更新，请重新选择人员并确认调班"}
    if overlaps and confirmed_plan is None:
        return {"ok": False, "confirm_plan": plan, "overlap_details": overlap_details}

    for change in changes:
        conn.execute(
            """
            UPDATE shifts SET member1_id = ?, member2_id = ?
            WHERE round_id = ? AND shift_number = ?
            """,
            (change["after"][0], change["after"][1], round_id, change["shift_number"]),
        )

    # 页面只展示本轮，但后续预排轮次仍在库里：调班后立刻按新末班与跨轮欠补重排
    round_row = get_round(conn, round_id)
    refreshed: list[int] = []
    if round_row:
        refreshed = regenerate_future_rounds(
            conn, from_round=int(round_row["round_number"]) + 1
        ).get("rounds", [])

    leave_name = names[leave_member_id]["name"]
    enter_name = names[enter_member_id]["name"]
    before_a_label = pair_label(conn, before_a[0], before_a[1])
    after_a_label = pair_label(conn, sequence[ia][0], sequence[ia][1])
    approval_note = "，已确认连续上岗" if overlaps else ""

    if is_cross_round:
        next_round_num = round_number + 1
        round_counts_after: Counter[int] = Counter()
        for m1, m2 in sequence:
            round_counts_after[m1] += 1
            round_counts_after[m2] += 1
        next_round_row = conn.execute(
            "SELECT id FROM rounds WHERE round_number = ?",
            (next_round_num,),
        ).fetchone()
        next_counts: Counter[int] = Counter()
        if next_round_row:
            for s in get_shifts_for_round(conn, next_round_row["id"]):
                next_counts[s["member1_id"]] += 1
                next_counts[s["member2_id"]] += 1
        enter_this = round_counts_after[enter_member_id]
        leave_this = round_counts_after[leave_member_id]
        enter_next = next_counts[enter_member_id]
        leave_next = next_counts[leave_member_id]
        before_b_label = f"第 {next_round_num} 轮原排班（补班结转）"
        after_b_label = f"第 {next_round_num} 轮：{enter_name} {enter_next} 次、{leave_name} {leave_next} 次"
        carry_desc = (
            f"第 {round_number} 轮 {enter_name} 共 {enter_this} 次、{leave_name} 共 {leave_this} 次，"
            f"第 {next_round_num} 轮已自动调整为 {enter_name} {enter_next} 次、{leave_name} {leave_next} 次"
        )
        participants_text = f"{leave_name} ↔ {enter_name}（跨轮调班，搭档继续{approval_note}；{carry_desc}）"
        action_summary = f"跨轮调班：{leave_name} ↔ {enter_name}（{carry_desc}{approval_note}）"
        shift_b_num = 0
        before_b_ids: list[int] = []
        after_b_ids: list[int] = []
        result_msg = (
            f"跨轮调班已生效：{leave_name} 与 {enter_name} 对调（搭档继续{approval_note}）。"
            f"现为 {after_a_label}；{carry_desc}"
        )
    else:
        assert sb is not None and before_b is not None and ib is not None
        before_b_label = pair_label(conn, before_b[0], before_b[1])
        after_b_label = pair_label(conn, sequence[ib][0], sequence[ib][1])
        extra = [
            f"第 {change['shift_number']} 班 {pair_label(conn, change['after'][0], change['after'][1])}"
            for change in changes
            if change["shift_number"] not in (sa["shift_number"], sb["shift_number"])
        ]
        extra_note = f"，一并调整：{'、'.join(extra)}" if extra else ""
        participants_text = f"{leave_name} ↔ {enter_name}（单人调班，搭档继续{approval_note}{extra_note}）"
        action_summary = f"调班：{leave_name} ↔ {enter_name}（搭档继续{approval_note}{extra_note}）"
        shift_b_num = sb["shift_number"]
        before_b_ids = list(before_b)
        after_b_ids = list(sequence[ib])
        suffix = f"；后续 {len(refreshed)} 轮已重排" if refreshed else ""
        result_msg = (
            f"调班已生效：{leave_name} 与 {enter_name} 对调（搭档继续{approval_note}{extra_note}）。"
            f"现为 {after_a_label}{suffix}"
        )

    if record:
        conn.execute(
            """
            INSERT INTO swap_records
                (round_id, shift_a_number, shift_b_number, before_a, before_b,
                 after_a, after_b, participants, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                round_id,
                sa["shift_number"],
                shift_b_num,
                before_a_label,
                before_b_label,
                after_a_label,
                after_b_label,
                participants_text,
                utc_now(),
            ),
        )
        history_log.log_action(
            conn,
            "swap",
            action_summary,
            {
                "round_id": round_id,
                "shift_a_number": sa["shift_number"],
                "shift_b_number": shift_b_num,
                "before_a": list(before_a),
                "before_b": before_b_ids,
                "after_a": list(sequence[ia]),
                "after_b": after_b_ids,
                "leave_name": leave_name,
                "enter_name": enter_name,
                "refreshed_future": True,
                "approved_overlaps": overlaps,
                "changes": changes,
                "cross_round": is_cross_round,
            },
        )

    return {
        "ok": True,
        "message": result_msg,
        "after_a": after_a_label,
        "after_b": after_b_label,
        "refreshed_rounds": refreshed,
        "cross_round": is_cross_round,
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
    """调班只针对最近一班：调走的人=当前班两人；换上的人=其余五人。"""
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


def regenerate_future_rounds(conn: sqlite3.Connection, from_round: int = 2) -> dict[str, Any]:
    """保留 from_round 之前的轮次，按避开搭档/偏好重排后续轮次。"""
    if from_round <= 1:
        return bootstrap_schedule(conn)

    anchor = conn.execute(
        "SELECT * FROM rounds WHERE round_number = ?",
        (from_round - 1,),
    ).fetchone()
    if not anchor:
        return bootstrap_schedule(conn)

    # 删除后续轮及关联（未展示的预排也一并更新）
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
        WHERE round_id = ?
        ORDER BY shift_number DESC
        LIMIT 1
        """,
        (anchor["id"],),
    ).fetchone()
    previous_last = (last["member1_id"], last["member2_id"]) if last else None

    base_order = [m["id"] for m in ordered_members(conn)]
    n_active = len(base_order)
    end_round = max(config.TOTAL_ROUNDS, from_round)
    created: list[int] = []
    for round_number in range(from_round, end_round + 1):
        rotate = (round_number - 1) % n_active
        prefer = base_order[rotate:] + base_order[:rotate]
        if round_number > n_active:
            prefer = list(reversed(prefer))
        target_counts = _compute_carryover_targets(conn, round_number - 1, base_order)
        if all(c == config.SHIFTS_PER_MEMBER for c in target_counts.values()):
            shifts, _meta = generate_schedule_with_previous(conn, previous_last, prefer)
        else:
            shifts = _generate_custom_count_round(conn, target_counts, previous_last, prefer)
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
