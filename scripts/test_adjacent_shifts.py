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


if __name__ == "__main__":
    unittest.main()
