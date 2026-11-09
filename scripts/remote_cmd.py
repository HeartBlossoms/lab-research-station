import os
import sys

import paramiko

HOST = os.environ.get("LAB_BOARD_HOST", "10.51.6.100")
USER = os.environ.get("LAB_BOARD_USER", "root")
PASSWORD = os.environ.get("LAB_BOARD_PASS", "")
cmds = sys.argv[1:] or ["uname -a"]

if not PASSWORD:
    raise SystemExit("请设置环境变量 LAB_BOARD_PASS")

client = paramiko.SSHClient()
client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
client.connect(HOST, username=USER, password=PASSWORD, timeout=20)
for cmd in cmds:
    print(f"===== {cmd} =====")
    _stdin, stdout, stderr = client.exec_command(cmd, timeout=120)
    sys.stdout.write(stdout.read().decode("utf-8", errors="replace"))
    err = stderr.read().decode("utf-8", errors="replace")
    if err:
        sys.stdout.write(err)
    print("exit:", stdout.channel.recv_exit_status())
client.close()
