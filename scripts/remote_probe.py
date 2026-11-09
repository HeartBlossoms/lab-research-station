import os
import sys

import paramiko

HOST = os.environ.get("LAB_BOARD_HOST", "10.51.6.100")
USER = os.environ.get("LAB_BOARD_USER", "root")
PASSWORD = os.environ.get("LAB_BOARD_PASS", "")


def main() -> None:
    if not PASSWORD:
        raise SystemExit("请设置环境变量 LAB_BOARD_PASS")
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    client.connect(HOST, username=USER, password=PASSWORD, timeout=15)
    cmds = [
        "uname -a",
        "cat /etc/os-release | head -n 8",
        "which python3; python3 --version",
        "systemctl is-enabled lab-glass-duty; systemctl is-active lab-glass-duty",
        "ip -4 addr show eth0 | sed -n '1,20p'",
    ]
    for cmd in cmds:
        print(f"\n===== {cmd} =====")
        _stdin, stdout, stderr = client.exec_command(cmd, timeout=30)
        sys.stdout.write(stdout.read().decode("utf-8", errors="replace"))
        err = stderr.read().decode("utf-8", errors="replace")
        if err.strip():
            sys.stdout.write("[stderr] " + err)
    client.close()


if __name__ == "__main__":
    main()
