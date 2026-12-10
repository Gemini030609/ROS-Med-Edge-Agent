"""Compare workspace file hashes with the Jetson copy over SFTP.

The password is read from stdin and is never written to disk or the result.
"""

from __future__ import annotations

import getpass
import hashlib
import json
import posixpath
import sys
from pathlib import Path

import paramiko


ROOT = Path(__file__).resolve().parents[1]
REMOTE_ROOT = "/home/jetson/Desktop/med-agent_ws"


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def workspace_files() -> list[str]:
    paths: set[str] = set()
    for base in (ROOT / "src" / "med_agent_cpp", ROOT / "test"):
        if not base.exists():
            continue
        for path in base.rglob("*"):
            if not path.is_file() or "__pycache__" in path.parts:
                continue
            paths.add(path.relative_to(ROOT).as_posix())
    for relative in (
        "src/med_agent/launch/med_agent.launch.py",
        "src/med_agent_cpp/CMakeLists.txt",
        "src/med_agent_cpp/package.xml",
    ):
        if (ROOT / relative).is_file():
            paths.add(relative)
    return sorted(paths)


def main() -> int:
    password = (getpass.getpass("Jetson password: ") if sys.stdin.isatty()
                else sys.stdin.readline().rstrip("\r\n"))
    if not password:
        print("missing password", file=sys.stderr)
        return 2
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    client.connect("192.168.0.100", username="jetson", password=password,
                   timeout=12, banner_timeout=12, auth_timeout=12)
    try:
        _, host_out, _ = client.exec_command("hostname; uname -m; date -u +%FT%TZ")
        host_lines = host_out.read().decode("utf-8", errors="replace").splitlines()
        sftp = client.open_sftp()
        try:
            mismatches = []
            checked = 0
            for relative in workspace_files():
                checked += 1
                local_hash = sha256(ROOT / relative)
                remote_path = posixpath.join(REMOTE_ROOT, relative)
                try:
                    digest = hashlib.sha256()
                    with sftp.open(remote_path, "rb") as handle:
                        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                            digest.update(chunk)
                    remote_hash = digest.hexdigest()
                except (OSError, IOError, EOFError) as exc:
                    remote_hash = "MISSING:" + type(exc).__name__
                if local_hash != remote_hash:
                    mismatches.append({"path": relative, "local": local_hash,
                                       "remote": remote_hash})
            print(json.dumps({"host": host_lines[0] if host_lines else "",
                              "arch": host_lines[1] if len(host_lines) > 1 else "",
                              "utc": host_lines[2] if len(host_lines) > 2 else "",
                              "checked": checked,
                              "same": checked - len(mismatches),
                              "mismatches": mismatches},
                             ensure_ascii=False, indent=2))
        finally:
            sftp.close()
    finally:
        client.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
