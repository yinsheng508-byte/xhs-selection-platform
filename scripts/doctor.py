"""环境自检（Mac / Windows 通用，只读，不修改任何东西）。

用法：uv run python scripts/doctor.py
输出每一项的检查结果：[OK] 就绪 / [提示] 可选或需留意 / [必须] 必须处理。
"""

from __future__ import annotations

import os
import platform
import re
import shutil
import socket
import subprocess
import sys
import unicodedata
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
IS_WIN = os.name == "nt"
IS_MAC = sys.platform == "darwin"
results: list[tuple[str, str, str]] = []


def add(level: str, name: str, detail: str) -> None:
    results.append((level, name, detail))


def version_of(cmd: str, *args: str) -> str | None:
    exe = shutil.which(cmd)
    if not exe:
        return None
    try:
        out = subprocess.run([exe, *args], check=False, capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.TimeoutExpired):
        return None
    text = (out.stdout or out.stderr).strip()
    match = re.search(r"(\d+)\.(\d+)(?:\.(\d+))?", text)
    return match.group(0) if match else text[:40]


def as_tuple(v: str) -> tuple[int, ...]:
    return tuple(int(x) for x in re.findall(r"\d+", v)[:3])


def read_env() -> dict[str, str]:
    env_file = ROOT / ".env"
    values: dict[str, str] = {}
    if env_file.is_file():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, value = line.split("=", 1)
                values[key.strip()] = value.strip().strip("'\"")
    return values


def check_tools() -> None:
    py = sys.version_info
    if (py.major, py.minor) == (3, 12):
        add("ok", "Python", f"{py.major}.{py.minor}.{py.micro}")
    else:
        add("err", "Python", f"当前 {py.major}.{py.minor}，需要 3.12（用 uv run 运行本脚本）")

    for cmd, required, hint in (
        ("git", True, "安装 Git"),
        ("uv", True, "安装 uv：https://docs.astral.sh/uv/"),
    ):
        v = version_of(cmd, "--version")
        add("ok" if v else ("err" if required else "warn"), cmd, v or f"未找到，{hint}")

    node = version_of("node", "--version")
    if not node:
        add("warn", "Node.js", "未找到（只用 Web 时需要）")
    else:
        t = as_tuple(node)
        good = t >= (22, 12) or ((20, 19) <= t < (21,))
        add("ok" if good else "err", "Node.js", node if good else f"{node}，需要 20.19+ 或 22.12+")

    pnpm = version_of("pnpm", "--version")
    if not pnpm:
        add("warn", "pnpm", "未找到（只用 Web 时需要）：npm install --global pnpm@11.2.2")
    else:
        add("ok" if pnpm.startswith("11.") else "warn", "pnpm", pnpm)


def check_project() -> None:
    venv_py = ROOT / (".venv/Scripts/python.exe" if IS_WIN else ".venv/bin/python")
    add("ok" if venv_py.exists() else "err", "Python 依赖", "已安装" if venv_py.exists()
        else "未安装，先运行安装脚本")
    web_modules = ROOT / "apps/web/node_modules"
    add("ok" if web_modules.exists() else "warn", "前端依赖",
        "已安装" if web_modules.exists() else "未安装（只用 Web 时需要）")
    capture = ROOT / ("data/capture-runtime/Scripts/python.exe" if IS_WIN
                      else "data/capture-runtime/bin/python")
    add("ok" if capture.exists() else "warn", "抓包环境",
        "已安装" if capture.exists() else "未安装（手机采集时需要，安装脚本加 --with-capture / -WithCapture）")


def check_env() -> None:
    env = read_env()
    if not env:
        add("err", ".env 配置", "不存在：复制 .env.example 为 .env 并修改")
        return
    if any("REPLACE_ME" in v for v in env.values()):
        add("err", ".env 配置", "仍含 REPLACE_ME，请改成你自己的数据库密码")
    else:
        add("ok", ".env 配置", "已填写")
    url = env.get("XHS_DATABASE_URL", "")
    parts = urlsplit(url.replace("postgresql+psycopg", "postgresql"))
    host, port = parts.hostname or "127.0.0.1", parts.port or 5432
    try:
        with socket.create_connection((host, port), timeout=3):
            add("ok", "PostgreSQL", f"{host}:{port} 可连接")
    except OSError:
        add("err", "PostgreSQL", f"{host}:{port} 连不上：确认 PostgreSQL 16 已安装并启动")
    ua = env.get("XHS_MONITOR_UA_PLATFORM")
    expected = "Windows" if IS_WIN else "macOS" if IS_MAC else "Linux"
    if ua and ua != expected:
        add("warn", "监控 UA 平台", f".env 写的是 {ua}，本机是 {expected}（一般改成一致）")


def find_adb() -> str | None:
    candidates: list[Path] = []
    if IS_MAC:
        candidates.append(Path("/Applications/MuMuPlayer.app/Contents/MacOS/MuMuEmulator.app"
                               "/Contents/MacOS/tools/adb"))
    if IS_WIN:
        for drive in ("C:", "D:", "E:"):
            for sub in ("leidian\\LDPlayer9", "LDPlayer\\LDPlayer9", "Program Files\\ldplayer9box"):
                candidates.append(Path(f"{drive}\\{sub}\\adb.exe"))
    for path in candidates:
        if path.is_file():
            return str(path)
    return shutil.which("adb")


def check_device() -> None:
    adb = find_adb()
    emulator = "MuMu" if IS_MAC else "雷电" if IS_WIN else "Android 模拟器"
    if not adb:
        add("warn", "ADB / 模拟器", f"未发现 {emulator} 的 adb（只用手机采集 / 千帆时需要）")
        return
    try:
        out = subprocess.run([adb, "devices"], check=False, capture_output=True, text=True, timeout=15).stdout
    except (OSError, subprocess.TimeoutExpired):
        add("warn", "ADB / 模拟器", f"{adb} 无法执行")
        return
    devices = [ln.split()[0] for ln in out.splitlines()[1:] if ln.strip().endswith("device")]
    if devices:
        add("ok", "ADB / 模拟器", f"{adb}；在线设备：{', '.join(devices)}")
    else:
        add("warn", "ADB / 模拟器", f"{adb}；当前没有在线设备，请先启动{emulator}并开启 ADB")


def main() -> int:
    if IS_WIN:
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except AttributeError:
            pass
    system = {"darwin": "macOS", "win32": "Windows"}.get(sys.platform, platform.system())
    print(f"系统：{system} {platform.release()}（{platform.machine()}）  项目：{ROOT}")
    check_tools()
    check_project()
    check_env()
    check_device()
    icons = {"ok": "[OK]  ", "warn": "[提示]", "err": "[必须]"}

    def cells(text: str) -> int:
        return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in text)

    width = max(cells(name) for _, name, _ in results)
    for level, name, detail in results:
        print(f"{icons[level]} {name}{' ' * (width - cells(name))}  {detail}")
    errors = sum(1 for level, _, _ in results if level == "err")
    print(f"\n{'全部必需项就绪。' if not errors else f'有 {errors} 项标记为 [必须]，请先处理。'}")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
