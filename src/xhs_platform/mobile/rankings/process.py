"""Verify a ranking capture child before reclaiming an interrupted run."""

import json
import os
import shutil
import subprocess

from .models import RankingError


def process_info(pid):
    if type(pid) is not int or pid < 2:
        raise RankingError("CAPTURE_CHILD_OWNERSHIP_UNKNOWN", human=True)
    if os.name == "nt":
        script = (
            "[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false); "
            f"$p = Get-CimInstance Win32_Process -Filter 'ProcessId={pid}'; "
            "if ($p) { $p | Select-Object CreationDate,CommandLine | ConvertTo-Json -Compress }"
        )
        result = subprocess.run(
            [shutil.which("powershell.exe") or "powershell.exe", "-NoProfile", "-Command", script],
            capture_output=True, text=True, encoding="utf-8", timeout=10, check=False,
        )
        if result.returncode:
            raise RankingError("CAPTURE_CHILD_OWNERSHIP_UNKNOWN", human=True)
        return json.loads(result.stdout) if result.stdout.strip() else None
    birth = subprocess.run(
        ["ps", "-p", str(pid), "-o", "lstart="],
        capture_output=True, text=True, check=False,
    )
    if birth.returncode:
        return None
    command = subprocess.check_output(["ps", "-p", str(pid), "-o", "command="], text=True)
    return {"CreationDate": birth.stdout.strip(), "CommandLine": command}


def verify_child(pid, expected_birth, directory):
    info = process_info(pid)
    if info is None or info["CreationDate"] != expected_birth:
        return False
    command = info.get("CommandLine") or ""
    if "xhs_platform.mobile.rankings.capture" not in command or str(directory) not in command:
        raise RankingError("CAPTURE_CHILD_OWNERSHIP_UNKNOWN", human=True)
    return True


def stop_child(pid):
    if os.name == "nt":
        result = subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            capture_output=True, timeout=10, check=False,
        )
        if result.returncode and process_info(pid) is not None:
            raise RankingError("CAPTURE_CHILD_STOP_UNKNOWN", human=True)
    else:
        import signal
        import time

        os.kill(pid, signal.SIGTERM)
        for _ in range(30):
            check = subprocess.run(
                ["ps", "-p", str(pid), "-o", "stat="],
                capture_output=True, text=True, check=False,
            )
            if check.returncode or check.stdout.strip().startswith("Z"):
                return
            time.sleep(0.1)
        raise RankingError("CAPTURE_CHILD_STOP_UNKNOWN", human=True)
