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


if __name__ == "__main__":
    unittest.main()
