"""Create private GitHub repo (if needed) and push current master."""
from __future__ import annotations

import json
import subprocess
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GIT = r"D:\Git\cmd\git.exe"
REPO = "lab-glass-duty"


def git_credential() -> tuple[str, str]:
    proc = subprocess.run(
        [GIT, "credential", "fill"],
        input="protocol=https\nhost=github.com\n\n",
        text=True,
        capture_output=True,
        check=False,
    )
    user = password = ""
    for line in proc.stdout.splitlines():
        if line.startswith("username="):
            user = line.split("=", 1)[1]
        elif line.startswith("password="):
            password = line.split("=", 1)[1]
    if not user or not password:
        raise RuntimeError("无法从 git credential 读取 GitHub 凭据")
    return user, password


def api(user: str, password: str, method: str, path: str, body: dict | None = None):
    data = None if body is None else json.dumps(body).encode("utf-8")
    req = urllib.request.Request(
        f"https://api.github.com{path}",
        data=data,
        method=method,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "lab-glass-duty-deploy",
            "Content-Type": "application/json",
        },
    )
    # Prefer token as Bearer if it looks like a PAT; else Basic
    if password.startswith(("ghp_", "github_pat_")):
        req.add_header("Authorization", f"Bearer {password}")
    else:
        import base64

        token = base64.b64encode(f"{user}:{password}".encode()).decode()
        req.add_header("Authorization", f"Basic {token}")
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return resp.status, json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        return exc.code, detail


def main() -> None:
    user, password = git_credential()
    print("github user:", user)
    status, payload = api(
        user,
        password,
        "POST",
        "/user/repos",
        {
            "name": REPO,
            "private": True,
            "description": "Lab glass washing duty schedule (Flask) for campus LAN / LubanCat 3588",
            "auto_init": False,
        },
    )
    if status in (201,):
        print("created:", payload.get("html_url"))
        clone = payload["clone_url"]
    elif status == 422 and "already exists" in str(payload).lower():
        print("repo already exists")
        clone = f"https://github.com/{user}/{REPO}.git"
    else:
        raise RuntimeError(f"create repo failed: {status} {payload}")

    subprocess.run([GIT, "remote", "remove", "origin"], cwd=ROOT, check=False)
    subprocess.run([GIT, "remote", "add", "origin", clone], cwd=ROOT, check=True)
    subprocess.run([GIT, "branch", "-M", "main"], cwd=ROOT, check=True)
    subprocess.run([GIT, "push", "-u", "origin", "main"], cwd=ROOT, check=True)
    print("PUSH_OK", clone)


if __name__ == "__main__":
    main()
