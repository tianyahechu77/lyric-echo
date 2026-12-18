"""停止自检进程（自检是随程序后台运行的，一般不需要手动停）。"""
from __future__ import annotations

import json
import subprocess

PS = ("$ErrorActionPreference='SilentlyContinue';"
      "Get-CimInstance Win32_Process | Select-Object ProcessId,CommandLine | ConvertTo-Json -Compress")


def main() -> None:
    p = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", PS],
                       capture_output=True, timeout=30, creationflags=0x08000000)
    raw = ""
    for enc in ("utf-8-sig", "mbcs"):
        try:
            raw = (p.stdout or b"").decode(enc)
            break
        except Exception:
            continue
    try:
        data = json.loads(raw or "[]")
    except Exception:
        data = []
    if isinstance(data, dict):
        data = [data]
    killed = 0
    for item in data:
        cmd = item.get("CommandLine") or ""
        if "\\selfcheck.py" in cmd or "/selfcheck.py" in cmd:
            subprocess.run(["taskkill", "/F", "/PID", str(item.get("ProcessId"))],
                           capture_output=True, creationflags=0x08000000)
            killed += 1
    print(f"已停止自检进程 {killed} 个")


if __name__ == "__main__":
    main()
