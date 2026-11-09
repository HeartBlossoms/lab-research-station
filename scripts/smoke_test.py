from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import create_app
from db import db_session
import schedule_logic as logic


def main() -> None:
    app = create_app()
    c = app.test_client()
    r = c.get("/login")
    assert r.status_code == 200
    assert "实验室洗玻璃轮班".encode("utf-8") in r.data

    r = c.post(
        "/login",
        data={"username": "a", "password": "demo123"},
        follow_redirects=True,
    )
    assert r.status_code == 200

    with db_session(immediate=True) as conn:
        cur = logic.get_current_pending_shift(conn)
        if not cur:
            open_pub = conn.execute(
                "SELECT id FROM rounds WHERE status = 'published' LIMIT 1"
            ).fetchone()
            if not open_pub:
                admin = conn.execute(
                    "SELECT id FROM members WHERE username = 'a'"
                ).fetchone()
                created = logic.create_draft_round(conn, admin["id"])
                logic.publish_round(conn, created["round_id"])

    for path in ["/", "/schedule", "/history", "/preferences", "/swap", "/admin"]:
        rr = c.get(path)
        assert rr.status_code == 200, path

    print("SMOKE_OK")


if __name__ == "__main__":
    main()
