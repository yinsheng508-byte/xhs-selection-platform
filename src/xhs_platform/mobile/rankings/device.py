"""Single verified emulator writer, native controls only; no screenshots or OCR."""

from xhs_platform.core import filelock as fcntl
import hashlib
import json
import os
import re
import shutil
import subprocess
import time
import xml.etree.ElementTree as ET
from pathlib import Path

from xhs_platform.mobile.capture.proxy import AdbBackend
from xhs_platform.mobile.device.driver import focused_current
from xhs_platform.mobile.device.protocol import Deadline, MobileError
from xhs_platform.mobile.device.session import SDKProcess

from .models import RankingError

ADB = "/Applications/MuMuPlayer.app/Contents/MacOS/MuMuEmulator.app/Contents/MacOS/tools/adb"
MUMU = "/Applications/MuMuPlayer.app/Contents/MacOS/mumutool"
XHS, QIANFAN = "com.xingin.xhs", "com.xingin.eva"


class Device:
    def __init__(self, run_id, expected=None):
        self.run_id, self.expected, self.lock = run_id, expected, None
        self.width, self.height = 0, 0
        self.backend, self.binding = None, None
        self.owned_marker = False
        self.expected_package = None
        self.sdk = None
        self.last_observation = None

    def acquire(self):
        try:
            if os.name == "nt":
                install = os.environ.get("XHS_RANK_LDPLAYER_DIR")
                index = os.environ.get("XHS_RANK_LDPLAYER_INDEX", "0")
                if not install or not index.isdecimal():
                    raise RankingError("LDPLAYER_CONFIGURATION_REQUIRED", human=True)
                script = Path(__file__).resolve().parents[4] / "scripts/windows/ldplayer-preflight.ps1"
                device = json.loads(subprocess.check_output(
                    [shutil.which("powershell.exe") or "powershell.exe", "-NoProfile",
                     "-ExecutionPolicy", "Bypass",
                     "-File", str(script), "-InstallDir", install, "-Index", index],
                    text=True, timeout=120,
                ))
                adb_path = device["adb_path"]
                serial = device["serial"]
                bundle = str(Path(device["install_dir"]).resolve()) + "#" + index
            else:
                info = json.loads(subprocess.check_output([MUMU, "info", "all"], text=True, timeout=10))
                devices = [
                    d for d in info["return"]["results"] if d["index"] == 0 and d["state"] == "running"
                ]
                if len(devices) != 1:
                    raise RankingError("EMULATOR_1_NOT_RUNNING", human=True)
                device = devices[0]
                adb_path = ADB
                serial = "127.0.0.1:" + str(device["adb_port"])
                bundle = device["bundle_path"]
            self.backend = AdbBackend(adb_path, serial)
            self.binding = {
                "index": int(index) if os.name == "nt" else 0,
                "bundle": bundle,
                "serial": self.backend.serial,
                "boot": self.backend.boot_id,
            }
            if self.expected and self.expected["bundle"] != self.binding["bundle"]:
                raise RankingError("DEVICE_IDENTITY_CHANGED", human=True)
            root = Path.home() / ".cache/xhs-platform/mobile-locks"
            root.mkdir(parents=True, exist_ok=True, mode=0o700)
            self.lock = (
                root / (hashlib.sha256(self.backend.boot_id.encode()).hexdigest() + ".lock")
            ).open("a+")
            try:
                fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                self.lock.close()
                self.lock = None
                raise RankingError("DEVICE_BUSY", human=True) from None
            self.lock.seek(0)
            prior = self.lock.read().strip()
            if prior:
                try:
                    if json.loads(prior).get("ranking_run") != self.run_id:
                        raise RankingError("DEVICE_PREVIOUS_OWNER_UNKNOWN", human=True)
                except ValueError:
                    raise RankingError("DEVICE_PREVIOUS_OWNER_UNKNOWN", human=True) from None
            self.lock.seek(0)
            self.lock.truncate()
            self.lock.write(json.dumps({"ranking_run": self.run_id, "pid": os.getpid()}))
            self.lock.flush()
            self.owned_marker = True
            self.binding["apps"] = {}
            for package in (XHS, QIANFAN):
                installed = subprocess.run(
                    [self.backend.adb, "-s", self.backend.serial, "shell", "pm", "path", package],
                    capture_output=True, text=True, timeout=10, check=False,
                )
                if not installed.stdout.startswith("package:"):
                    raise RankingError(
                        "APP_NOT_INSTALLED", human=True, details={"package": package}
                    )
                info = self.call("shell", "dumpsys", "package", package)
                match = re.search(r"versionName=([^\s]+)", info)
                self.binding["apps"][package] = match.group(1) if match else "unknown"
            sizes = re.findall(r"(\d+)x(\d+)", self.call("shell", "wm", "size"))
            self.width, self.height = map(int, sizes[-1])
            return self.binding
        except (OSError, ValueError, KeyError, subprocess.SubprocessError):
            raise RankingError("DEVICE_DISCOVERY_FAILED", human=True) from None

    def call(self, *args):
        try:
            return self.backend.call(*args)
        except RankingError:
            raise
        except Exception:  # noqa: BLE001 -- sanitize native transport exceptions at the adapter boundary
            raise RankingError(
                "NATIVE_COMMAND_FAILED", details={"operation": " ".join(args[:3])}
            ) from None

    def activity(self):
        text = self.call("shell", "dumpsys", "activity", "activities")
        lines = [
            s for s in text.splitlines() if "mResumedActivity" in s or "topResumedActivity" in s
        ]
        return " ".join(lines)[:600]

    def ui(self, *, timeout=15, anchor=None):
        deadline = Deadline(timeout)
        if not self.sdk:
            self.sdk = SDKProcess(self.backend.serial, self.backend.adb, deadline,
                                  lock_fd=self.lock.fileno())
        while True:
            try:
                observation = self.sdk.call(
                    "observe", {"identity": self.binding["boot"], "screenshot": False}, deadline
                )
                self.last_observation = observation
                root = ET.fromstring(observation["xml"])
            except MobileError as error:
                if (
                    error.code == "OBSERVATION_INCONSISTENT"
                    and deadline.started + deadline.seconds - time.monotonic() > 0.5
                ):
                    time.sleep(0.3)
                    continue
                raise RankingError(
                    "NATIVE_OBSERVATION_FAILED", details={"cause": error.code}
                ) from None
            except (KeyError, ET.ParseError):
                raise RankingError("NATIVE_HIERARCHY_UNREADABLE") from None
            before, after = observation["before"], observation["after"]
            if self.expected_package and any(
                p.get("package") != self.expected_package for p in (before, after)
            ):
                raise RankingError(
                    "APP_CONTEXT_CHANGED",
                    details={
                        "expected": self.expected_package,
                        "before": before,
                        "observed": after,
                    },
                )
            if before == after and after.get("package") == XHS:
                from xhs_platform.mobile.page_detection import detect

                page = detect(observation)
                if page["page_type"] == "risk_challenge":
                    raise RankingError(
                        "APP_ACCESS_REQUIRES_HUMAN",
                        human=True,
                        details={"reason": page["block_reason"], "activity": after.get("activity")},
                    )
            if (
                before == after
                and any(
                    (n.get("text") or n.get("content-desc"))
                    and (not self.expected_package or n.get("package") == self.expected_package)
                    for n in root.iter("node")
                )
                and (not anchor or self.candidates(root, anchor))
            ):
                return root
            if deadline.started + deadline.seconds - time.monotonic() < 0.5:
                raise RankingError(
                    "PAGE_STRUCTURE_NOT_READY", details={"activity": after, "anchor": anchor}
                )
            time.sleep(0.3)

    def candidates(self, root, label=None, editable=False):
        found = {}
        exact_text = not editable and any(n.get("text") == label for n in root.iter("node"))
        for node in root.iter("node"):
            if editable:
                if node.get("class") != "android.widget.EditText":
                    continue
            elif (
                node.get("text") != label
                if exact_text
                else label not in (node.get("text"), node.get("content-desc"))
            ):
                continue
            numbers = re.findall(r"\d+", node.get("bounds", ""))
            if len(numbers) != 4:
                continue
            x1, y1, x2, y2 = map(int, numbers)
            if (
                x2 <= x1
                or y2 <= y1
                or not (0 <= x1 < x2 <= self.width and 0 <= y1 < y2 <= self.height)
            ):
                continue
            center = ((x1 + x2) // 2, (y1 + y2) // 2)
            found[center] = node
        return found

    def tap(self, label, root=None, required=True):
        root = (
            root
            if root is not None
            else (
                self.sales_root()
                if label == "销量"
                else self.ui(anchor=label if required else None)
            )
        )
        nodes = self.candidates(root, label)
        if not nodes and not required:
            return False
        if len(nodes) != 1:
            raise RankingError(
                "CONTROL_NOT_UNIQUE",
                details={"label": label, "matches": len(nodes), "activity": self.activity()},
            )
        self.tap_point(*next(iter(nodes)))
        return True

    def sales_root(self):
        deadline = Deadline(15)
        dismissed = False
        while True:
            try:
                root = self.ui(timeout=deadline.remaining())
            except MobileError:
                raise RankingError("SALES_CONTROL_NOT_READY") from None
            texts = {n.get("text") for n in root.iter("node")}
            known_offer = bool(texts & {"关注并领取", "关注领取", "立即使用"}) and any(
                any(word in text for word in ("福利", "优惠券", "领券")) for text in texts if text
            )
            if known_offer and not dismissed:
                self.back()  # Only this observed offer; never follow or claim it.
                dismissed = True
            elif self.candidates(root, "销量"):
                return root
            if deadline.started + deadline.seconds - time.monotonic() < 0.5:
                raise RankingError("SALES_CONTROL_NOT_READY")
            time.sleep(0.25)

    def tap_point(self, x, y):
        self.call("shell", "input", "tap", str(x), str(y))

    def back(self):
        self.call("shell", "input", "keyevent", "4")

    def swipe(self, *, down=False):
        x = str(self.width // 2)
        start, end = (0.30, 0.80) if down else (0.80, 0.30)
        self.call(
            "shell",
            "input",
            "swipe",
            x,
            str(int(self.height * start)),
            x,
            str(int(self.height * end)),
            "500",
        )

    def open(self, package, uri=None):
        if package not in (XHS, QIANFAN):
            raise RankingError("APP_NOT_ALLOWED")
        self.expected_package = package
        if not uri and package == XHS:
            focus = focused_current(self.call("shell", "dumpsys", "window", "displays"))
            if focus["package"] == XHS and focus["activity"].endswith(
                (".GlobalSearchActivity", ".IndexActivityV2")
            ):
                self.ui()  # Fresh stable/risk check, not just resumed Activity text.
                return
        if uri:
            self.call(
                "shell",
                "am",
                "start",
                "-W",
                "-a",
                "android.intent.action.VIEW",
                "-d",
                uri,
                "-p",
                package,
            )
        else:
            resolution = self.call(
                "shell",
                "cmd",
                "package",
                "resolve-activity",
                "--brief",
                "-a",
                "android.intent.action.MAIN",
                "-c",
                "android.intent.category.LAUNCHER",
                package,
            )
            component = resolution.splitlines()[-1]
            if not component.startswith(package + "/"):
                raise RankingError("APP_LAUNCH_COMPONENT_UNKNOWN")
            self.call("shell", "am", "start", "-W", "-n", component)
        time.sleep(1)
        if package not in self.activity():
            raise RankingError("APP_FOREGROUND_UNPROVEN", details={"expected": package})

    def goto_rank(self):
        self.call("shell", "am", "force-stop", QIANFAN)
        self.open(QIANFAN)
        self.tap("数据", self.ui(anchor="数据"))
        # Fixed route confirmed by the user: Data → top tab strip → Market.
        # Return to the top using native scrolls; do not search the home tool menu.
        for _ in range(3):
            root = self.ui()
            if self.tap("市场", root, required=False):
                break
            self.swipe(down=True)
        else:
            raise RankingError("MARKET_ENTRY_NOT_FOUND")
        for label in ("笔记排行", "成交榜", "优秀账号"):
            self.tap(label, self.ui(anchor=label))
            time.sleep(0.25)

    def search(self, user_id):
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", user_id):
            raise RankingError("INVALID_USER_ID")
        self.open(XHS)
        for _ in range(6):
            root = self.ui()
            editable = self.candidates(root, editable=True)
            if editable:
                point, node = next(iter(editable.items()))
                self.tap_point(*point)
                self.call("shell", "input", "keyevent", "123")
                self.call(
                    "shell",
                    "input",
                    "keyevent",
                    *(["67"] * min(128, max(32, len(node.get("text", "")) + 2))),
                )
                self.call("shell", "input", "text", user_id)
                self.call("shell", "input", "keyevent", "66")
                time.sleep(0.4)
                self.tap("用户")
                return
            if self.tap("搜索", root, required=False):
                continue
            self.back()
        raise RankingError("SEARCH_CONTROL_NOT_FOUND", details={"activity": self.activity()})

    def enter_shop(self, profile_link):
        self.open(XHS, profile_link)
        root = self.ui()
        for label in ("店铺", "进店逛逛", "进入店铺"):
            if self.tap(label, root, required=False):
                self.ready_shop()
                return
        raise RankingError("SHOP_ENTRY_UNKNOWN", details={"activity": self.activity()})

    def ready_shop(self):
        self.sales_root()  # A known offer can appear immediately after entry.
        activity = self.activity()
        if "ShopDetailActivity" not in activity:
            raise RankingError("SHOP_ACTIVITY_UNPROVEN", details={"activity": activity})

    def verify_access(self):
        # Human recovery is checked by observation before any navigation/request.
        self.expected_package = XHS
        self.ui()

    def close(self, *, preserve=False):
        if self.sdk:
            if not self.sdk.stop(graceful=True):
                raise RankingError("NATIVE_EXECUTOR_STOP_UNKNOWN", human=True)
            self.sdk = None
        if self.lock:
            if not preserve and self.owned_marker:
                self.lock.seek(0)
                self.lock.truncate()
                self.lock.flush()
            self.lock.close()
            self.lock = None
