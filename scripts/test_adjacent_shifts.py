import re
import sqlite3
import unittest
from collections import Counter
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import config
from db import db_session
import history_log
import magnet_logic
import schedule_logic


class AdjacentShiftTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        database = Path(directory) / "schedule.db"
        self.enterContext(patch.multiple(config, DATA_DIR=database.parent, DATABASE_PATH=database))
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

    def test_magnet_completion_records_actual_pair_and_undo_restores_schedule(self):
        with db_session(immediate=True) as conn:
            people = schedule_logic.name_to_id(conn)
            changed = magnet_logic.apply_magnet_person_swap(conn, people["卢新福"], people["韩旭"])
            self.assertTrue(changed["ok"], changed)
            self.assertTrue(magnet_logic.complete_magnet_shift(conn)["ok"])
            current = magnet_logic.get_current_magnet_shift(conn)
            self.assertEqual(current["shift_number"], 2)
            self.assertSetEqual({current["member1_name"], current["member2_name"]}, {"吴劲锐", "崔颖璇"})
            before = magnet_logic.list_magnet_shifts(conn)

        actual = [people["吴劲锐"], people["韩旭"]]
        page = self.client.get("/duty?duty=magnet")
        self.assertIn('name="magnet-member2"', page.get_data(as_text=True))
        for invalid in ([actual[0], actual[0]], [actual[0], 999]):
            response = self.client.post("/api/magnet/complete", json={
                "shift_id": current["id"], "actual_member_ids": invalid,
            })
            self.assertEqual(response.status_code, 400)

        data = {"shift_id": current["id"], "actual_member_ids": actual}
        response = self.client.post("/api/magnet/complete", json=data)
        self.assertEqual(response.status_code, 200, response.get_json())
        self.assertTrue(self.client.post("/api/magnet/complete", json=data).get_json()["already_done"])
        with db_session() as conn:
            shifts = magnet_logic.list_magnet_shifts(conn)
            self.assertEqual(shifts[0], before[0])
            self.assertEqual(shifts[1]["status"], "completed")
            pairs = [{s["member1_id"], s["member2_id"]} for s in shifts]
            self.assertEqual(pairs[1], set(actual))
            self.assertEqual(Counter(member for pair in pairs for member in pair), {m: 2 for m in people.values()})
            self.assertTrue(all(not (a & b) for a, b in zip(pairs[1:], pairs[2:])))
            self.assertIn("吴劲锐 · 韩旭", magnet_logic.latest_magnet_undoable(conn)["summary"])

        response = self.client.post("/api/magnet/undo", json={"admin_password": config.ADMIN_PASSWORD})
        self.assertEqual(response.status_code, 200, response.get_json())
        with db_session() as conn:
            self.assertEqual(magnet_logic.list_magnet_shifts(conn), before)

    def test_history_table_check_preserves_the_write_lock(self):
        with db_session(immediate=True) as conn, closing(sqlite3.connect(config.DATABASE_PATH, timeout=0)) as other:
            history_log.ensure_history_tables(conn)
            with self.assertRaisesRegex(sqlite3.OperationalError, "locked"):
                other.execute("BEGIN IMMEDIATE")


if __name__ == "__main__":
    unittest.main()
