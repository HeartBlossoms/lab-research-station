import re
import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import config
from db import db_session
import history_log
import magnet_logic
import schedule_logic


SEVEN_MEMBER_MAGNET_SHIFTS = [
    ("申亚杰", "卢新福"),
    ("吴劲锐", "崔颖璇"),
    ("刘渝凡", "申亚杰"),
    ("吴劲锐", "王鹏超"),
    ("崔颖璇", "韩旭"),
    ("卢新福", "刘渝凡"),
    ("韩旭", "王鹏超"),
]


class AdjacentShiftTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        database = Path(directory) / "schedule.db"
        self.enterContext(
            patch.multiple(
                config,
                DATA_DIR=database.parent,
                DATABASE_PATH=database,
                INACTIVE_MEMBERS=set(),
                SHIFTS_PER_ROUND=7,
                MAGNET_SHIFTS=SEVEN_MEMBER_MAGNET_SHIFTS,
            )
        )
        from app import create_app

        self.client = create_app().test_client()

    def test_reset_after_completed_swap_keeps_adjacent_pairs_distinct(self):
        with db_session(immediate=True) as conn:
            current = schedule_logic.get_current_pending_shift(conn)
            substitute = schedule_logic.name_to_id(conn)["吴劲锐"]
            swapped = schedule_logic.apply_person_swap(conn, current["member1_id"], substitute)
            self.assertTrue(swapped["ok"], swapped)
            self.assertTrue(schedule_logic.complete_current_shift(conn)["ok"])
            completed = history_log._collect_completed_facts(conn)
            pending = schedule_logic.get_current_pending_shift(conn)

        response = self.client.post("/admin", data={
            "action": "reset_schedule", "admin_password": config.ADMIN_PASSWORD,
        }, follow_redirects=True)
        self.assertIn("已保留已开始轮次的排班", response.get_data(as_text=True))

        with db_session() as conn:
            self.assertEqual(history_log._collect_completed_facts(conn), completed)
            self.assertFalse(schedule_logic.has_pending_adjacency_conflict(conn))
            current = schedule_logic.get_current_pending_shift(conn)
            for key in ("shift_number", "member1_id", "member2_id"):
                self.assertEqual(current[key], pending[key])

    def test_normal_reset_still_succeeds(self):
        with db_session(immediate=True) as conn:
            result = history_log.reset_to_default(conn)
            self.assertTrue(result["ok"], result)
            self.assertFalse(schedule_logic.has_pending_adjacency_conflict(conn))

    def test_glass_swap_warns_then_allows_confirmed_consecutive_shifts(self):
        with db_session() as conn:
            current = schedule_logic.get_current_pending_shift(conn)
            substitute = schedule_logic.name_to_id(conn)["刘渝凡"]
        route = "/duty/swap?duty=glass"
        warning = self.client.post(route, data={
            "glass_shift_id": current["id"],
            "leave_member_id": current["member1_id"],
            "enter_member_id": substitute,
        })
        self.assertEqual(warning.status_code, 200)
        html = warning.get_data(as_text=True)
        self.assertIn("强制调班", html)
        self.assertIn("崔颖璇：第 1 轮第 5 班、第 1 轮第 6 班", html)
        token = re.search(r'name="confirm_glass_swap" value="([^"]+)"', html).group(1)

        self.client.get(route)  # 取消链接回到表单，不写班表。
        with db_session() as conn:
            self.assertEqual(schedule_logic.get_current_pending_shift(conn), current)
        approved = self.client.post(route, data={"confirm_glass_swap": token}, follow_redirects=True)
        self.assertIn("已确认连续上岗", approved.get_data(as_text=True))
        with db_session() as conn:
            self.assertEqual(schedule_logic.get_current_pending_shift(conn)["member1_id"], substitute)
            self.assertFalse(schedule_logic.has_pending_adjacency_conflict(conn))

        for expected_shift in range(3, 7):
            with db_session() as conn:
                pending = schedule_logic.get_current_pending_shift(conn)
                self.assertEqual(pending["shift_number"], expected_shift)
            completed = self.client.post("/api/complete", json={"shift_id": pending["id"]})
            self.assertEqual(completed.status_code, 200, completed.get_json())

    def test_glass_confirmation_rejects_a_stale_shift(self):
        with db_session() as conn:
            current = schedule_logic.get_current_pending_shift(conn)
            substitute = schedule_logic.name_to_id(conn)["韩旭"]
        route = "/duty/swap?duty=glass"
        warning = self.client.post(route, data={
            "glass_shift_id": current["id"],
            "leave_member_id": current["member2_id"],
            "enter_member_id": substitute,
        })
        token = re.search(
            r'name="confirm_glass_swap" value="([^"]+)"', warning.get_data(as_text=True)
        ).group(1)

        self.assertEqual(self.client.post("/api/complete", json={"shift_id": current["id"]}).status_code, 200)
        with db_session() as conn:
            next_shift = schedule_logic.get_current_pending_shift(conn)
        refused = self.client.post(route, data={"confirm_glass_swap": token})
        self.assertIn("当前班次已更新", refused.get_data(as_text=True))
        with db_session() as conn:
            self.assertEqual(schedule_logic.get_current_pending_shift(conn), next_shift)

    def test_both_completion_endpoints_reject_legacy_consecutive_assignments(self):
        with db_session(immediate=True) as conn:
            glass = schedule_logic.get_current_pending_shift(conn)
            previous = schedule_logic.get_adjacent_shifts(conn, glass)["previous"]
            conn.execute(
                "UPDATE shifts SET member1_id = ? WHERE id = ?",
                (previous["member1_id"], glass["id"]),
            )
            result = magnet_logic.complete_magnet_shift(conn)
            self.assertTrue(result["ok"], result)
            magnet = result["next"]
            previous = magnet_logic.get_adjacent_magnet(conn, magnet)["previous"]
            conn.execute(
                "UPDATE magnet_shifts SET member1_id = ? WHERE id = ?",
                (previous["member1_id"], magnet["id"]),
            )

        for route, current in (("/api/complete", glass), ("/api/magnet/complete", magnet)):
            with self.subTest(route=route):
                response = self.client.post(route, json={"shift_id": current["id"]})
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.get_json()["code"], "consecutive_shift")

        with db_session() as conn:
            self.assertEqual(schedule_logic.get_current_pending_shift(conn)["id"], glass["id"])
            self.assertEqual(magnet_logic.get_current_magnet_shift(conn)["id"], magnet["id"])

    def test_history_table_check_preserves_the_write_lock(self):
        with db_session(immediate=True) as conn, closing(sqlite3.connect(config.DATABASE_PATH, timeout=0)) as other:
            history_log.ensure_history_tables(conn)
            with self.assertRaisesRegex(sqlite3.OperationalError, "locked"):
                other.execute("BEGIN IMMEDIATE")

    def test_magnet_completes_scheduled_pair_without_participant_form(self):
        with db_session() as conn:
            current = magnet_logic.get_current_magnet_shift(conn)
        html = self.client.get("/duty?duty=magnet").get_data(as_text=True)
        self.assertNotIn('name="magnet-member2"', html)
        response = self.client.post("/api/magnet/complete", json={"shift_id": current["id"]})
        self.assertEqual(response.status_code, 200, response.get_json())
        with db_session() as conn:
            saved = conn.execute("SELECT * FROM magnet_shifts WHERE id = ?", (current["id"],)).fetchone()
            self.assertEqual(saved["status"], "completed")
            self.assertEqual(saved["member1_id"], current["member1_id"])
            self.assertEqual(saved["member2_id"], current["member2_id"])

    def test_undo_restores_assignments_from_an_existing_magnet_completion(self):
        with db_session(immediate=True) as conn:
            before = magnet_logic.list_magnet_shifts(conn)
            first, later = before[0], before[4]
            conn.execute("UPDATE magnet_shifts SET member2_id = ? WHERE id = ?", (later["member2_id"], first["id"]))
            conn.execute("UPDATE magnet_shifts SET member2_id = ? WHERE id = ?", (first["member2_id"], later["id"]))
            conn.execute("UPDATE magnet_shifts SET status = 'completed', completed_at = ? WHERE id = ?", (
                "2026-11-27 08:00:00", first["id"],
            ))
            history_log.log_action(conn, "magnet_complete", "已登记的洗磁子完成", {
                "shift_id": first["id"],
                "shift_number": first["shift_number"],
                "assignment_changes": [
                    {"shift_id": shift["id"], "before": [shift["member1_id"], shift["member2_id"]]}
                    for shift in (first, later)
                ],
            })

        response = self.client.post("/api/magnet/undo", json={"admin_password": config.ADMIN_PASSWORD})
        self.assertEqual(response.status_code, 200, response.get_json())
        with db_session() as conn:
            self.assertEqual(magnet_logic.list_magnet_shifts(conn), before)

    def test_glass_swap_relaxes_avoid_pair_when_needed(self):
        with db_session(immediate=True) as conn:
            ids = schedule_logic.name_to_id(conn)
            # 合法 7 班分布（第 1-2 班已完成：吴+王、韩+卢）：
            # 第 3 班设为 刘渝凡+申亚杰，第 4 班 王鹏超+吴劲锐，第 5 班 崔颖璇+韩旭，第 6 班 卢新福+崔颖璇，第 7 班 申亚杰+刘渝凡
            round_id = schedule_logic.get_current_pending_shift(conn)["round_id"]
            conn.execute(
                "UPDATE shifts SET member1_id = ?, member2_id = ? WHERE round_id = ? AND shift_number = 3",
                (ids["刘渝凡"], ids["申亚杰"], round_id),
            )
            conn.execute(
                "UPDATE shifts SET member1_id = ?, member2_id = ? WHERE round_id = ? AND shift_number = 5",
                (ids["崔颖璇"], ids["韩旭"], round_id),
            )
            # 申亚杰 <-> 吴劲锐 会使第 3 班变为 刘渝凡+吴劲锐（AVOID_PAIRS），优先保证调班成功
            result = schedule_logic.apply_person_swap(conn, ids["申亚杰"], ids["吴劲锐"])
            self.assertTrue(result["ok"], result)
            updated = schedule_logic.get_current_pending_shift(conn)
            self.assertEqual(
                {updated["member1_id"], updated["member2_id"]},
                {ids["刘渝凡"], ids["吴劲锐"]},
            )

    def test_glass_swap_repairs_later_shifts_and_preserves_other_pairs_with_undo(self):
        with db_session(immediate=True) as conn:
            ids = schedule_logic.name_to_id(conn)
            # 合法 7 班分布（第 1 班 吴+王，第 2 班 韩+卢）：
            # 剩余 5 班每人次数：吴1 王1 韩1 卢1 崔2 申2 刘2
            # 令 卢新福 只出现在第 5 班且与 申亚杰 同班，直接对调会造成 (申亚杰, 申亚杰)
            round_id = schedule_logic.get_current_pending_shift(conn)["round_id"]
            custom = [
                (3, ids["申亚杰"], ids["崔颖璇"]),
                (4, ids["王鹏超"], ids["吴劲锐"]),
                (5, ids["申亚杰"], ids["卢新福"]),
                (6, ids["韩旭"], ids["刘渝凡"]),
                (7, ids["崔颖璇"], ids["刘渝凡"]),
            ]
            for num, m1, m2 in custom:
                conn.execute(
                    "UPDATE shifts SET member1_id = ?, member2_id = ? WHERE round_id = ? AND shift_number = ?",
                    (m1, m2, round_id, num),
                )
            before = [
                (s["shift_number"], s["member1_id"], s["member2_id"])
                for s in schedule_logic.get_shifts_for_round(conn, round_id)
            ]

            result = schedule_logic.apply_person_swap(conn, ids["申亚杰"], ids["卢新福"])
            if not result.get("ok") and result.get("confirm_plan"):
                result = schedule_logic.apply_person_swap(
                    conn, ids["申亚杰"], ids["卢新福"], confirmed_plan=result["confirm_plan"]
                )
            self.assertTrue(result["ok"], result)

            after_shifts = schedule_logic.get_shifts_for_round(conn, round_id)
            self.assertEqual(
                {after_shifts[2]["member1_id"], after_shifts[2]["member2_id"]},
                {ids["卢新福"], ids["崔颖璇"]},
            )
            ok, msg = schedule_logic.validate_shift_sequence(
                [(s["member1_id"], s["member2_id"]) for s in after_shifts],
                avoid_sets=None,
                check_adjacency=False,
            )
            self.assertTrue(ok, msg)
            # 原本未受影响的搭档（如 王鹏超+吴劲锐、韩旭+刘渝凡 等）应尽量保留
            orig_later_pairs = {frozenset((m1, m2)) for _, m1, m2 in custom[1:]}
            after_later_pairs = [
                frozenset((s["member1_id"], s["member2_id"])) for s in after_shifts[3:]
            ]
            self.assertGreaterEqual(sum(p in orig_later_pairs for p in after_later_pairs), 2)

            undone = history_log.undo_last(conn)
            self.assertTrue(undone["ok"], undone)
            restored = [
                (s["shift_number"], s["member1_id"], s["member2_id"])
                for s in schedule_logic.get_shifts_for_round(conn, round_id)
            ]
            self.assertEqual(restored, before)

    def test_magnet_swap_relaxes_avoid_pair_when_needed(self):
        with db_session(immediate=True) as conn:
            ids = schedule_logic.name_to_id(conn)
            # 默认洗磁子第 1-2 班完成后，第 3 班为 (刘渝凡, 申亚杰)，第 4 班为 (吴劲锐, 王鹏超)
            # 调整第 2 班避免与吴劲锐冲突，测试 申亚杰 <-> 吴劲锐 使第 3 班变为 刘渝凡+吴劲锐
            conn.execute(
                "UPDATE magnet_shifts SET member1_id = ?, member2_id = ? WHERE shift_number = 2",
                (ids["崔颖璇"], ids["韩旭"]),
            )
            conn.execute(
                "UPDATE magnet_shifts SET member1_id = ?, member2_id = ? WHERE shift_number = 5",
                (ids["吴劲锐"], ids["崔颖璇"]),
            )
            self.assertTrue(magnet_logic.complete_magnet_shift(conn)["ok"])
            self.assertTrue(magnet_logic.complete_magnet_shift(conn)["ok"])
            current = magnet_logic.get_current_magnet_shift(conn)
            self.assertEqual(
                {current["member1_id"], current["member2_id"]},
                {ids["刘渝凡"], ids["申亚杰"]},
            )
            result = magnet_logic.apply_magnet_person_swap(conn, ids["申亚杰"], ids["吴劲锐"])
            self.assertTrue(result["ok"], result)
            updated = magnet_logic.get_current_magnet_shift(conn)
            self.assertEqual(
                {updated["member1_id"], updated["member2_id"]},
                {ids["刘渝凡"], ids["吴劲锐"]},
            )

    def test_magnet_swap_repairs_later_shifts_and_undo_restores_all(self):
        with db_session(immediate=True) as conn:
            ids = schedule_logic.name_to_id(conn)
            # 7 人各恰好 2 次；第 1-2 班已完成，剩余 5 班中 卢新福 只出现在第 5 班且与 申亚杰 同班
            custom = [
                (1, ids["卢新福"], ids["王鹏超"], "completed"),
                (2, ids["韩旭"], ids["刘渝凡"], "completed"),
                (3, ids["申亚杰"], ids["崔颖璇"], "pending"),
                (4, ids["吴劲锐"], ids["王鹏超"], "pending"),
                (5, ids["申亚杰"], ids["卢新福"], "pending"),
                (6, ids["吴劲锐"], ids["韩旭"], "pending"),
                (7, ids["崔颖璇"], ids["刘渝凡"], "pending"),
            ]
            for num, m1, m2, status in custom:
                conn.execute(
                    """
                    UPDATE magnet_shifts
                    SET member1_id = ?, member2_id = ?, status = ?, completed_at = ?
                    WHERE shift_number = ?
                    """,
                    (m1, m2, status, "2026-11-28 10:00:00" if status == "completed" else None, num),
                )
            before = magnet_logic.list_magnet_shifts(conn)

            # 申亚杰 <-> 卢新福：卢新福后续只与申亚杰同班（第 5 班），必须拆配后续班次才能成功
            result = magnet_logic.apply_magnet_person_swap(conn, ids["申亚杰"], ids["卢新福"])
            self.assertTrue(result["ok"], result)

            after = magnet_logic.list_magnet_shifts(conn)
            self.assertEqual(
                {after[2]["member1_id"], after[2]["member2_id"]},
                {ids["卢新福"], ids["崔颖璇"]},
            )
            ok, msg = magnet_logic._validate_magnet_sequence(
                [(s["member1_id"], s["member2_id"]) for s in after],
                [s["status"] for s in after],
                avoid_sets=None,
            )
            self.assertTrue(ok, msg)

            undone = magnet_logic.undo_magnet_last(conn)
            self.assertTrue(undone["ok"], undone)
            self.assertEqual(magnet_logic.list_magnet_shifts(conn), before)


SIX_MEMBER_MAGNET_SHIFTS = [
    ("申亚杰", "韩旭"),
    ("吴劲锐", "王鹏超"),
    ("崔颖璇", "卢新福"),
    ("申亚杰", "吴劲锐"),
    ("韩旭", "崔颖璇"),
    ("王鹏超", "卢新福"),
]


class SixMemberScheduleTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        database = Path(directory) / "schedule.db"
        self.enterContext(
            patch.multiple(
                config,
                DATA_DIR=database.parent,
                DATABASE_PATH=database,
                INACTIVE_MEMBERS={"刘渝凡"},
                SHIFTS_PER_ROUND=6,
                MAGNET_SHIFTS=SIX_MEMBER_MAGNET_SHIFTS,
            )
        )
        from app import create_app

        self.client = create_app().test_client()

    def test_six_member_glass_and_magnet_schedules_exclude_inactive_member(self):
        with db_session() as conn:
            active_names = [m["name"] for m in schedule_logic.ordered_members(conn)]
            self.assertEqual(len(active_names), 6)
            self.assertNotIn("刘渝凡", active_names)

            current = schedule_logic.get_current_pending_shift(conn)
            self.assertIsNotNone(current)
            round_shifts = schedule_logic.get_shifts_for_round(conn, current["round_id"])
            self.assertEqual(len(round_shifts), 6)
            for s in round_shifts:
                self.assertNotIn("刘渝凡", (s["member1_name"], s["member2_name"]))
            ok, msg = schedule_logic.validate_shift_sequence(
                [(s["member1_id"], s["member2_id"]) for s in round_shifts]
            )
            self.assertTrue(ok, msg)

            magnet_shifts = magnet_logic.list_magnet_shifts(conn)
            self.assertEqual(len(magnet_shifts), 6)
            for s in magnet_shifts:
                self.assertNotIn("刘渝凡", (s["member1_name"], s["member2_name"]))
            ok, msg = magnet_logic._validate_magnet_sequence(
                [(s["member1_id"], s["member2_id"]) for s in magnet_shifts],
                [s["status"] for s in magnet_shifts],
            )
            self.assertTrue(ok, msg)

    def test_six_member_pages_render_dynamic_shift_counts(self):
        duty_html = self.client.get("/duty?duty=glass").get_data(as_text=True)
        self.assertIn("第 1 轮", duty_html)
        self.assertNotIn("第 1 / 14 轮", duty_html)
        self.assertNotIn("共 6 班", duty_html)
        self.assertNotIn("上次已洗", duty_html)
        self.assertNotIn("累计实际完成次数", duty_html)
        self.assertIn("/ 6 班", duty_html)
        hist_html = self.client.get("/duty/history?duty=glass").get_data(as_text=True)
        self.assertNotIn("全员实际完成次数", hist_html)
        glass_sched_html = self.client.get("/duty/schedule?duty=glass").get_data(as_text=True)
        self.assertIn("本轮实际完成次数（每人 2 次）", glass_sched_html)
        sched_html = self.client.get("/duty/schedule?duty=magnet").get_data(as_text=True)
        self.assertIn("本轮 6 班", sched_html)
        swap_html = self.client.get("/duty/swap?duty=magnet").get_data(as_text=True)
        self.assertIn("/ 6 班", swap_html)

    def test_six_member_glass_and_magnet_swaps_work(self):
        with db_session(immediate=True) as conn:
            current = schedule_logic.get_current_pending_shift(conn)
            ids = schedule_logic.name_to_id(conn)
            # 6 人模式第 3 班 (崔颖璇, 申亚杰)，与第 4 班中的 王鹏超 对调
            res = schedule_logic.apply_person_swap(conn, current["member1_id"], ids["王鹏超"])
            if not res.get("ok") and res.get("confirm_plan"):
                res = schedule_logic.apply_person_swap(
                    conn, current["member1_id"], ids["王鹏超"], confirmed_plan=res["confirm_plan"]
                )
            self.assertTrue(res["ok"], res)
            self.assertFalse(schedule_logic.has_pending_adjacency_conflict(conn))

            mcur = magnet_logic.get_current_magnet_shift(conn)
            mres = magnet_logic.apply_magnet_person_swap(conn, mcur["member1_id"], ids["崔颖璇"])
            self.assertTrue(mres["ok"], mres)


class CrossRoundSwapTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        database = Path(directory) / "schedule.db"
        self.enterContext(patch.multiple(config, DATA_DIR=database.parent, DATABASE_PATH=database))
        from app import create_app

        self.client = create_app().test_client()

    def test_last_shift_cross_round_swap_balances_next_round_and_records_detail(self):
        with db_session(immediate=True) as conn:
            # 完成第 1 轮第 3–6 班，只剩第 7 班（申亚杰 · 刘渝凡）
            for _ in range(4):
                self.assertTrue(schedule_logic.complete_current_shift(conn)["ok"])
            ids = schedule_logic.name_to_id(conn)
            current = schedule_logic.get_current_pending_shift(conn)
            self.assertEqual(current["round_number"], 1)
            self.assertEqual(current["shift_number"], 7)
            self.assertEqual(
                {current["member1_id"], current["member2_id"]},
                {ids["申亚杰"], ids["刘渝凡"]},
            )

            # 最后一班跨轮调班：刘渝凡 -> 王鹏超
            res = schedule_logic.apply_person_swap(conn, ids["刘渝凡"], ids["王鹏超"])
            self.assertTrue(res["ok"], res)
            self.assertTrue(res["cross_round"])
            self.assertIn("王鹏超 1 次", res["message"])
            self.assertIn("刘渝凡 3 次", res["message"])

            updated = schedule_logic.get_current_pending_shift(conn)
            self.assertEqual(
                {updated["member1_id"], updated["member2_id"]},
                {ids["申亚杰"], ids["王鹏超"]},
            )

            # 校验第 2 轮次数：王鹏超 1 次、刘渝凡 3 次、其余 5 人各 2 次，且无相邻重人
            r2 = conn.execute("SELECT id FROM rounds WHERE round_number = 2").fetchone()
            r2_shifts = schedule_logic.get_shifts_for_round(conn, r2["id"])
            r2_pairs = [(s["member1_id"], s["member2_id"]) for s in r2_shifts]
            r2_counts = {}
            for a, b in r2_pairs:
                r2_counts[a] = r2_counts.get(a, 0) + 1
                r2_counts[b] = r2_counts.get(b, 0) + 1
            self.assertEqual(r2_counts[ids["王鹏超"]], 1)
            self.assertEqual(r2_counts[ids["刘渝凡"]], 3)
            for name in ("吴劲锐", "韩旭", "卢新福", "崔颖璇", "申亚杰"):
                self.assertEqual(r2_counts[ids[name]], 2, name)
            ok, msg = schedule_logic.validate_shift_sequence(
                r2_pairs,
                previous_last=(updated["member1_id"], updated["member2_id"]),
                expected_counts=r2_counts,
            )
            self.assertTrue(ok, msg)

            # 校验第 3 轮已自动恢复全员 2 次
            r3 = conn.execute("SELECT id FROM rounds WHERE round_number = 3").fetchone()
            r3_shifts = schedule_logic.get_shifts_for_round(conn, r3["id"])
            ok3, msg3 = schedule_logic.validate_shift_sequence(
                [(s["member1_id"], s["member2_id"]) for s in r3_shifts],
                previous_last=r2_pairs[-1],
            )
            self.assertTrue(ok3, msg3)

            # 校验历史记录中写清了跨轮补班
            payload = schedule_logic.history_payload(conn)
            self.assertIn("跨轮调班", payload["swaps"][0]["participants"])
            self.assertIn("王鹏超 1 次", payload["swaps"][0]["participants"])
            self.assertIn("刘渝凡 3 次", payload["swaps"][0]["participants"])

            # 完成第 1 轮第 7 班进入第 2 轮，并验证第 2 轮内可以继续调班
            done = schedule_logic.complete_current_shift(conn)
            self.assertTrue(done["ok"], done)
            r2_cur = schedule_logic.get_current_pending_shift(conn)
            self.assertEqual(r2_cur["round_number"], 2)
            # 在第 2 轮内部挑一名非当前班且有后续班次的成员对调
            other_id = next(
                m["id"]
                for m in schedule_logic.ordered_members(conn)
                if m["id"] not in (r2_cur["member1_id"], r2_cur["member2_id"])
            )
            r2_swap = schedule_logic.apply_person_swap(conn, r2_cur["member1_id"], other_id)
            if not r2_swap.get("ok") and r2_swap.get("confirm_plan"):
                r2_swap = schedule_logic.apply_person_swap(
                    conn, r2_cur["member1_id"], other_id, confirmed_plan=r2_swap["confirm_plan"]
                )
            self.assertTrue(r2_swap["ok"], r2_swap)

        sched_html = self.client.get("/duty/schedule?duty=glass").get_data(as_text=True)
        self.assertIn("含跨轮补班调整", sched_html)

    def test_undo_cross_round_swap_restores_both_rounds(self):
        with db_session(immediate=True) as conn:
            for _ in range(4):
                self.assertTrue(schedule_logic.complete_current_shift(conn)["ok"])
            ids = schedule_logic.name_to_id(conn)
            res = schedule_logic.apply_person_swap(conn, ids["刘渝凡"], ids["王鹏超"])
            self.assertTrue(res["ok"], res)

            undone = history_log.undo_last(conn)
            self.assertTrue(undone["ok"], undone)

            cur = schedule_logic.get_current_pending_shift(conn)
            self.assertEqual(
                {cur["member1_id"], cur["member2_id"]},
                {ids["申亚杰"], ids["刘渝凡"]},
            )
            r2 = conn.execute("SELECT id FROM rounds WHERE round_number = 2").fetchone()
            r2_shifts = schedule_logic.get_shifts_for_round(conn, r2["id"])
            ok, msg = schedule_logic.validate_shift_sequence(
                [(s["member1_id"], s["member2_id"]) for s in r2_shifts],
                previous_last=(cur["member1_id"], cur["member2_id"]),
            )
            self.assertTrue(ok, msg)


if __name__ == "__main__":
    unittest.main()
