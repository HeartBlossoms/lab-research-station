"""只同步代码到 3588 并重启服务（不重装 wheels）。"""
from __future__ import annotations

import os
import posixpath
import sys
import time
from pathlib import Path

import paramiko

HOST = os.environ.get("LAB_BOARD_HOST", "10.51.6.100")
USER = os.environ.get("LAB_BOARD_USER", "root")
PASSWORD = os.environ.get("LAB_BOARD_PASS", "")
REMOTE = "/opt/lab-glass-duty"
ROOT = Path(__file__).resolve().parents[1]
SKIP = {".venv", "__pycache__", ".git", "scripts", "wheels_aarch64", "vendor", "data"}
INCLUDE = {".py", ".txt", ".md", ".css", ".js", ".html", ".bat", ".ps1", ".gitignore"}


def ensure_dir(sftp: paramiko.SFTPClient, remote: str) -> None:
    parts = remote.strip("/").split("/")
    cur = ""
    for p in parts:
        cur += "/" + p
        try:
            sftp.stat(cur)
        except FileNotFoundError:
            sftp.mkdir(cur)


def main() -> None:
    if not PASSWORD:
        raise SystemExit("请设置 LAB_BOARD_PASS")

    files: list[Path] = []
    for path in ROOT.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(ROOT)
        if any(part in SKIP for part in rel.parts):
            continue
        is_experiment_photo = rel.parts[:2] == ("static", "experiments") and path.suffix.lower() == ".jpg"
        if path.suffix.lower() not in INCLUDE and path.name != ".gitkeep" and not is_experiment_photo:
            continue
        files.append(rel)

    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    client.connect(HOST, username=USER, password=PASSWORD, timeout=20)
    sftp = client.open_sftp()
    for rel in files:
        remote = posixpath.join(REMOTE, *rel.parts)
        ensure_dir(sftp, posixpath.dirname(remote))
        sftp.put(str(ROOT / rel), remote)
        print("up", rel.as_posix())
    sftp.close()

    verify = r"""
import sys
sys.path.insert(0, "/opt/lab-glass-duty")
import urllib.request
from db import db_session
import schedule_logic as logic
print("HTTP", urllib.request.urlopen("http://127.0.0.1:8080/", timeout=5).status)
with db_session(immediate=True) as conn:
    logic.ensure_schedule_ready(conn)
    cur = logic.get_current_pending_shift(conn)
    pending = conn.execute(
        "SELECT COUNT(*) AS c FROM shifts WHERE status='pending'"
    ).fetchone()["c"]
    if cur:
        print(f"current {cur['member1_name']}+{cur['member2_name']} #{cur['shift_number']}")
    else:
        print("current None")
    print("pending_count", pending)
"""
    cmd = (
        "systemctl restart lab-glass-duty.service && sleep 2 && "
        "systemctl is-active lab-glass-duty.service && "
        f"PYTHONPATH={REMOTE}/vendor python3 - <<'PY'\n{verify}\nPY"
    )
    print("$", cmd.split("&&")[0].strip(), "...")
    _stdin, stdout, stderr = client.exec_command(cmd, timeout=90)
    out = stdout.read().decode("utf-8", errors="replace")
    err = stderr.read().decode("utf-8", errors="replace")
    code = stdout.channel.recv_exit_status()
    print(out)
    if err.strip():
        print(err)
    client.close()
    if code != 0:
        raise SystemExit(f"verify failed: {code}")
    print("SYNC_OK")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print("SYNC_FAIL:", exc, file=sys.stderr)
        sys.exit(1)
