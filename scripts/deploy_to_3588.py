"""把本地项目部署到鲁班猫 3588（Debian），离线安装依赖，并配置 systemd 开机自启。"""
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
REMOTE_DIR = "/opt/lab-glass-duty"
SERVICE_NAME = "lab-glass-duty"

ROOT = Path(__file__).resolve().parents[1]
WHEELS_DIR = ROOT / "wheels_aarch64"
SKIP_DIRS = {".venv", "__pycache__", ".git", "scripts", "wheels_aarch64", "vendor"}
INCLUDE_SUFFIXES = {".py", ".txt", ".md", ".css", ".js", ".html", ".bat", ".ps1", ".gitignore"}


def run(client: paramiko.SSHClient, cmd: str, check: bool = True) -> str:
    print(f"$ {cmd}")
    _stdin, stdout, stderr = client.exec_command(cmd, timeout=300)
    out = stdout.read().decode("utf-8", errors="replace")
    err = stderr.read().decode("utf-8", errors="replace")
    code = stdout.channel.recv_exit_status()
    if out.strip():
        print(out.rstrip())
    if err.strip():
        print(err.rstrip())
    if check and code != 0:
        raise RuntimeError(f"command failed ({code}): {cmd}\n{err}")
    return out


def ensure_remote_dir(sftp: paramiko.SFTPClient, remote: str) -> None:
    parts = remote.strip("/").split("/")
    cur = ""
    for p in parts:
        cur += "/" + p
        try:
            sftp.stat(cur)
        except FileNotFoundError:
            sftp.mkdir(cur)


def upload_file(sftp: paramiko.SFTPClient, local: Path, remote: str) -> None:
    ensure_remote_dir(sftp, posixpath.dirname(remote))
    print(f"upload {local.relative_to(ROOT)}")
    sftp.put(str(local), remote)


def upload_tree(sftp: paramiko.SFTPClient, local: Path, remote: str) -> None:
    ensure_remote_dir(sftp, remote)
    for path in local.rglob("*"):
        rel = path.relative_to(local)
        if any(part in SKIP_DIRS for part in rel.parts):
            continue
        remote_path = posixpath.join(remote, *rel.parts)
        if path.is_dir():
            ensure_remote_dir(sftp, remote_path)
            continue
        if path.suffix.lower() not in INCLUDE_SUFFIXES and path.name not in {
            "schedule.db",
            ".gitkeep",
        }:
            if not (len(rel.parts) >= 2 and rel.parts[0] == "data"):
                continue
        upload_file(sftp, path, remote_path)


def main() -> None:
    if not WHEELS_DIR.exists() or not any(WHEELS_DIR.glob("*.whl")):
        raise RuntimeError(f"缺少离线依赖目录: {WHEELS_DIR}")
    if not PASSWORD:
        raise RuntimeError("请先设置环境变量 LAB_BOARD_PASS（板卡 SSH 密码）")

    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    print(f"connect {USER}@{HOST} ...")
    client.connect(HOST, username=USER, password=PASSWORD, timeout=20)

    run(client, "python3 -m pip --version")
    run(client, f"rm -rf {REMOTE_DIR}/vendor {REMOTE_DIR}/wheels && mkdir -p {REMOTE_DIR}/vendor {REMOTE_DIR}/wheels {REMOTE_DIR}/data")

    sftp = client.open_sftp()
    upload_tree(sftp, ROOT, REMOTE_DIR)
    for wheel in sorted(WHEELS_DIR.glob("*.whl")):
        upload_file(sftp, wheel, f"{REMOTE_DIR}/wheels/{wheel.name}")
    sftp.close()

    run(
        client,
        f"cd {REMOTE_DIR} && python3 -m pip install --no-index --find-links={REMOTE_DIR}/wheels "
        f"--target {REMOTE_DIR}/vendor {REMOTE_DIR}/wheels/*.whl",
    )

    start_sh = f"""#!/bin/bash
cd {REMOTE_DIR}
export PYTHONPATH={REMOTE_DIR}/vendor
exec /usr/bin/python3 app.py
"""
    run(client, f"cat > {REMOTE_DIR}/start.sh << 'EOF'\n{start_sh}EOF")
    run(client, f"chmod +x {REMOTE_DIR}/start.sh")

    unit = f"""[Unit]
Description=Lab Glass Duty Schedule Web
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory={REMOTE_DIR}
Environment=PYTHONUNBUFFERED=1
Environment=PYTHONPATH={REMOTE_DIR}/vendor
ExecStart=/usr/bin/python3 {REMOTE_DIR}/app.py
Restart=always
RestartSec=3
User=root

[Install]
WantedBy=multi-user.target
"""
    run(client, f"cat > /etc/systemd/system/{SERVICE_NAME}.service << 'EOF'\n{unit}EOF")
    run(client, "systemctl daemon-reload")
    run(client, f"systemctl enable {SERVICE_NAME}.service")
    run(client, f"systemctl restart {SERVICE_NAME}.service")
    time.sleep(2)
    run(client, f"systemctl --no-pager --full status {SERVICE_NAME}.service | sed -n '1,30p'", check=False)
    run(client, "ss -lntp | grep 8080 || true", check=False)
    run(
        client,
        "PYTHONPATH=/opt/lab-glass-duty/vendor python3 - <<'PY'\n"
        "import urllib.request\n"
        "print('HTTP', urllib.request.urlopen('http://127.0.0.1:8080/', timeout=5).status)\n"
        "PY",
    )

    print("\nDEPLOY_OK")
    print(f"Board URL: http://{HOST}:8080/")
    client.close()


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print("DEPLOY_FAIL:", exc, file=sys.stderr)
        sys.exit(1)
