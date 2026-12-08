"""Single macOS launchd authority for this checkout's bootstrap processes."""

import argparse
from xhs_platform.core import filelock as fcntl
import hashlib
import json
import os
import plistlib
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx
from dotenv import dotenv_values

from xhs_platform.core.cli import fetch_health
from xhs_platform.core.config import Settings, load_settings, settings_file


class RuntimeFailure(RuntimeError):
    pass


def backend_revision(root: Path) -> str:
    """Fingerprint process code/startup config; Vue content uses Vite HMR instead."""
    digest = hashlib.sha256()
    files = list((root / "src").rglob("*.py"))
    files += [
        root / relative
        for relative in (
            "pyproject.toml",
            "uv.lock",
            "scripts/mac/dev",
            "pnpm-lock.yaml",
            "apps/web/package.json",
            "apps/web/vite.config.ts",
        )
    ]
    for path in sorted(files):
        if path.is_file():
            digest.update(str(path.relative_to(root)).encode())
            digest.update(b"\0")
            digest.update(path.read_bytes())
            digest.update(b"\0")
    return digest.hexdigest()


class Runtime:
    components = ("api", "web", "worker")

    def __init__(self, root: Path, *, require_settings=True):
        self.root = root.resolve()
        self.collector_config = None
        self.env_file = settings_file(self.root)
        # Recovery must remain available even after .env becomes invalid.
        self.settings = load_settings(env_file=self.env_file) if require_settings else None
        self.config_hash = None
        self.worker_mode = "bootstrap_idle"
        self.code_hash = backend_revision(self.root) if require_settings else None
        if require_settings:
            file_values = dotenv_values(self.env_file)
            default_url = Settings.model_fields["database_url"].default.get_secret_value()
            if self.settings.database_url.get_secret_value() != file_values.get(
                "XHS_DATABASE_URL", default_url
            ):
                raise RuntimeFailure("DATABASE_OVERRIDE_REQUIRES_ENV_FILE")
            self.config_hash = hashlib.sha256(self.env_file.read_bytes()).hexdigest()
        self.domain = f"gui/{os.getuid()}"
        self.prefix = (
            "local.xhs-selection." + hashlib.sha256(str(self.root).encode()).hexdigest()[:10]
        )
        self.agents = Path.home() / "Library/LaunchAgents"
        self.logs = self.root / "data/logs"
        self.logs.mkdir(parents=True, exist_ok=True)
        self.agents.mkdir(parents=True, exist_ok=True)

    def managed_components(self):
        return (
            (*self.components, "collector")
            if self.collector_config or self.plist_path("collector").exists()
            else self.components
        )

    def label(self, component):
        return f"{self.prefix}.{component}"

    def plist_path(self, component):
        return self.agents / f"{self.label(component)}.plist"

    def spec(self, component):
        if component == "web":
            node = shutil.which("node")
            if not node:
                raise RuntimeFailure("NODE_NOT_FOUND")
            args = [
                node,
                str(self.root / "apps/web/node_modules/vite/bin/vite.js"),
                "--host",
                "127.0.0.1",
                "--port",
                str(self.settings.web_port),
                "--strictPort",
            ]
            cwd = self.root / "apps/web"
        else:
            args = [
                str(
                    self.root
                    / ".venv/bin"
                    / (
                        "xhs-api"
                        if component == "api"
                        else "xhs-mobile-agent"
                        if component == "collector"
                        else "xhs-monitor-worker"
                    )
                )
            ]
            if component == "worker" and self.worker_mode == "bootstrap_idle":
                args += ["--bootstrap-idle"]
            if component == "collector":
                if not self.collector_config:
                    raise RuntimeFailure("COLLECTOR_CONFIG_REQUIRED")
                args += ["--config", str(self.collector_config)]
            cwd = self.root
        spec = {
            "Label": self.label(component),
            "ProgramArguments": args,
            "WorkingDirectory": str(cwd),
            "RunAtLoad": True,
            "KeepAlive": True,
            "ThrottleInterval": 3,
            "EnvironmentVariables": {
                "XHS_ENV_FILE": str(self.env_file),
                "XHS_REPOSITORY_ROOT": str(self.root),
                "XHS_CONFIG_SHA256": self.config_hash,
                "XHS_CODE_SHA256": self.code_hash,
                "XHS_API_PORT": str(self.settings.api_port),
                "XHS_WEB_PORT": str(self.settings.web_port),
                "XHS_EXPECTED_DATABASE": self.settings.expected_database,
                "PYTHONUNBUFFERED": "1",
                "PATH": "/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin",
            },
            "StandardOutPath": str(self.logs / f"{component}.log"),
            "StandardErrorPath": str(self.logs / f"{component}.log"),
        }

        if component == "collector":
            spec["KeepAlive"] = False  # A risk/clean exit must never restart into the next keyword.
            spec["EnvironmentVariables"]["XHS_COLLECTOR_CONFIG_PATH"] = str(self.collector_config)
            spec["EnvironmentVariables"]["XHS_COLLECTOR_CONFIG_SHA256"] = hashlib.sha256(
                self.collector_config.read_bytes()
            ).hexdigest()
        if component == "worker" and self.worker_mode != "bootstrap_idle":
            spec["KeepAlive"] = {"SuccessfulExit": False}
        return spec

    def launch(self, *arguments):
        return subprocess.run(
            ["launchctl", *arguments], check=False, capture_output=True, text=True, timeout=10
        )

    def job_output(self, component):
        result = self.launch("print", f"{self.domain}/{self.label(component)}")
        # launchctl reports 113 for an absent service, 112 for an unavailable domain.
        # Permission/domain/query failures must never be treated as successful absence.
        if result.returncode == 113:
            return None
        if result.returncode:
            raise RuntimeFailure(f"SERVICE_QUERY_FAILED:{component}:{result.returncode}")
        return result.stdout

    def job(self, component):
        output = self.job_output(component)
        if output is None:
            return {"loaded": False, "alive": False, "pid": None}
        path = re.search(r"^\s*path = (.+)$", output, re.MULTILINE)
        program = re.search(r"^\s*program = (.+)$", output, re.MULTILINE)
        spec = self.owned_plist(component)
        if (
            not spec
            or not path
            or Path(path[1]) != self.plist_path(component)
            or not program
            or program[1] != spec["ProgramArguments"][0]
        ):
            raise RuntimeFailure(f"SERVICE_OWNERSHIP_MISMATCH:{component}")
        pid = re.search(r"^\s*pid = (\d+)$", output, re.MULTILINE)
        alive = bool(pid and "state = running" in output)
        return {"loaded": True, "alive": alive, "pid": int(pid[1]) if pid else None}

    def owned_plist(self, component):
        path = self.plist_path(component)
        if not path.exists():
            return None
        try:
            with path.open("rb") as file:
                spec = plistlib.load(file)
        except (ValueError, plistlib.InvalidFileException):
            raise RuntimeFailure(f"INVALID_SERVICE_PLIST:{component}") from None
        if not isinstance(spec, dict):
            raise RuntimeFailure(f"INVALID_SERVICE_PLIST:{component}")
        environment = spec.get("EnvironmentVariables", {})
        args = spec.get("ProgramArguments")
        if (
            not isinstance(environment, dict)
            or not isinstance(args, list)
            or not args
            or not all(isinstance(arg, str) for arg in args)
        ):
            raise RuntimeFailure(f"INVALID_SERVICE_PLIST:{component}")
        if component == "web":
            executable_owned = (
                Path(args[0]).is_absolute()
                and Path(args[0]).name == "node"
                and len(args) > 1
                and args[1] == str(self.root / "apps/web/node_modules/vite/bin/vite.js")
            )
        else:
            executable = (
                "xhs-api"
                if component == "api"
                else "xhs-mobile-agent"
                if component == "collector"
                else "xhs-monitor-worker"
            )
            executable_owned = args[0] == str(self.root / ".venv/bin" / executable)
        owns_root = environment.get("XHS_REPOSITORY_ROOT") == str(self.root)
        # Previous F01 jobs used the fixed .env path as their checkout marker.
        legacy_root = "XHS_REPOSITORY_ROOT" not in environment and environment.get(
            "XHS_ENV_FILE"
        ) == str(self.root / ".env")
        allowed_cwd = str(self.root / "apps/web" if component == "web" else self.root)
        if (
            spec.get("Label") != self.label(component)
            or spec.get("WorkingDirectory") != allowed_cwd
            or not (owns_root or legacy_root)
            or not executable_owned
        ):
            raise RuntimeFailure(f"PLIST_OWNERSHIP_MISMATCH:{component}")
        return spec

    @staticmethod
    def ensure_port_free(port):
        with socket.socket() as listener:
            try:
                listener.bind(("127.0.0.1", port))
            except OSError:
                raise RuntimeFailure(f"PORT_OCCUPIED:{port}") from None

    @staticmethod
    def owns_port(pid, port):
        result = subprocess.run(
            ["/usr/sbin/lsof", "-nP", "-a", "-p", str(pid), f"-iTCP:{port}", "-sTCP:LISTEN", "-Fn"],
            check=False,
            capture_output=True,
            text=True,
            timeout=5,
        )
        return result.returncode == 0 and f"n127.0.0.1:{port}" in result.stdout.splitlines()

    def state(self, component):
        state = self.job(component)
        state.update(component=component, label=self.label(component), healthy=False)
        state["restart_required"] = False
        if state["loaded"]:
            env = self.owned_plist(component)["EnvironmentVariables"]
            state["restart_required"] = (
                env.get("XHS_CONFIG_SHA256") != self.config_hash
                or env.get("XHS_CODE_SHA256") != self.code_hash
            )
        if component == "collector":
            state.update(mode="goods_collection", healthy=state["alive"])
            if state["loaded"]:
                path = Path(env.get("XHS_COLLECTOR_CONFIG_PATH", ""))
                state["restart_required"] = (
                    state["restart_required"]
                    or not path.is_file()
                    or hashlib.sha256(path.read_bytes()).hexdigest()
                    != env.get("XHS_COLLECTOR_CONFIG_SHA256")
                )
            return state
        if component == "worker":
            state.update(
                mode=(
                    "bootstrap_idle"
                    if "--bootstrap-idle" in self.owned_plist(component)["ProgramArguments"]
                    else "monitor"
                )
                if state["loaded"]
                else "stopped",
                healthy=None,
            )
            return state
        if not state["alive"]:
            return state
        port = self.settings.api_port if component == "api" else self.settings.web_port
        if not self.owns_port(state["pid"], port):
            return state
        if component == "api":
            report, code = fetch_health(f"http://127.0.0.1:{port}")
            state["healthy"] = code == 0
            state["database"] = report.get("database")
        else:
            try:
                response = httpx.get(f"http://127.0.0.1:{port}/", timeout=2, trust_env=False)
                state["healthy"] = response.status_code == 200 and 'id="app"' in response.text
            except httpx.HTTPError:
                pass
        return state

    def stop_one(self, component):
        state = self.job(component)  # Verify ownership before bootout, never kill by name/port.
        if state["loaded"]:
            result = self.launch("bootout", f"{self.domain}/{self.label(component)}")
            if result.returncode:
                raise RuntimeFailure(f"STOP_FAILED:{component}")
            deadline = time.monotonic() + 5
            while self.job_output(component) is not None:
                if time.monotonic() >= deadline:
                    raise RuntimeFailure(f"STOP_TIMEOUT:{component}")
                time.sleep(0.05)
        if self.owned_plist(component):
            self.plist_path(component).unlink()

    def stop(self):
        failures = []
        components = self.managed_components()
        for component in reversed(components):
            try:
                self.stop_one(component)
            except (RuntimeFailure, OSError, subprocess.SubprocessError):
                failures.append(component)
        if failures:
            raise RuntimeFailure("STOP_INCOMPLETE:" + ",".join(failures))
        return [self.state(component) for component in components]

    def start(self, with_worker=False, collector_config=None, collector_only=False):
        if collector_config:
            path = Path(collector_config).absolute()
            if not path.is_file() or path.is_symlink() or path.stat().st_mode & 0o077:
                raise RuntimeFailure("COLLECTOR_CONFIG_PRIVATE_REQUIRED")
            self.collector_config = path
        if collector_only and not self.collector_config:
            raise RuntimeFailure("COLLECTOR_CONFIG_REQUIRED")
        components = (
            ["collector"]
            if collector_only
            else list(self.components if with_worker else self.components[:2])
        )
        if self.collector_config and "collector" not in components:
            components.append("collector")
        specs = {component: self.spec(component) for component in components}
        for component in components:
            state = self.job(component)
            if state["loaded"]:
                if self.owned_plist(component) != specs[component]:
                    raise RuntimeFailure(f"CONFIG_CHANGED_STOP_FIRST:{component}")
            else:
                args = specs[component]["ProgramArguments"]
                if not Path(args[0]).is_file() or not os.access(args[0], os.X_OK):
                    raise RuntimeFailure(f"EXECUTABLE_NOT_FOUND:{component}")
                if component == "web" and not Path(args[1]).is_file():
                    raise RuntimeFailure("WEB_ENTRY_NOT_FOUND")
                self.owned_plist(component)
                if component not in ("worker", "collector"):
                    self.ensure_port_free(
                        self.settings.api_port if component == "api" else self.settings.web_port
                    )
        created = []
        try:
            for component in components:
                if not self.job(component)["loaded"]:
                    spec = specs[component]
                    path = self.plist_path(component)
                    self.owned_plist(component)
                    with tempfile.NamedTemporaryFile(
                        dir=self.agents, prefix=self.label(component), suffix=".tmp", delete=False
                    ) as file:
                        temp = Path(file.name)
                        try:
                            plistlib.dump(spec, file)
                            file.flush()
                            temp.replace(path)
                        finally:
                            temp.unlink(missing_ok=True)
                    created.append(component)
                    result = self.launch("bootstrap", self.domain, str(path))
                    if result.returncode:
                        raise RuntimeFailure(f"START_FAILED:{component}")
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                states = [self.state(component) for component in components]
                if all(
                    s["alive"] and (s["healthy"] is True or s["component"] == "worker")
                    for s in states
                ):
                    return states
                time.sleep(0.2)
            raise RuntimeFailure("START_HEALTH_TIMEOUT")
        except (RuntimeFailure, OSError, subprocess.SubprocessError, KeyboardInterrupt) as error:
            failures = []
            for component in reversed(created):
                try:
                    self.stop_one(component)
                except (RuntimeFailure, OSError, subprocess.SubprocessError):
                    failures.append(component)
            code = str(error) if isinstance(error, RuntimeFailure) else "START_SYSTEM_ERROR"
            if isinstance(error, KeyboardInterrupt):
                code = "START_INTERRUPTED"
            if failures:
                code += ";ROLLBACK_INCOMPLETE:" + ",".join(failures)
            raise RuntimeFailure(code) from None


def main():
    parser = argparse.ArgumentParser(description="Manage only this checkout's launchd processes")
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("action", choices=["start", "status", "stop"])
    workers = parser.add_mutually_exclusive_group()
    workers.add_argument("--with-bootstrap-worker", action="store_true")
    workers.add_argument("--with-monitor-worker", action="store_true")
    parser.add_argument("--collector-config", type=Path)
    parser.add_argument("--collector-only", action="store_true")
    args = parser.parse_args()
    if sys.platform != "darwin":
        parser.exit(2, "macOS launchd is required for this runtime manager.\n")
    try:
        os.chdir(args.root)
        lock_dir = args.root / "data/runtime"
        lock_dir.mkdir(parents=True, exist_ok=True)
        with (lock_dir / "manager.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            runtime = Runtime(args.root, require_settings=args.action != "stop")
            if args.action == "start":
                runtime.worker_mode = "monitor" if args.with_monitor_worker else "bootstrap_idle"
                states = runtime.start(
                    args.with_bootstrap_worker or args.with_monitor_worker,
                    args.collector_config,
                    args.collector_only,
                )
            elif args.action == "stop":
                states = runtime.stop()
            else:
                states = [runtime.state(c) for c in runtime.managed_components()]
            failed = args.action == "status" and any(
                s["loaded"] and (not s["alive"] or s["healthy"] is False or s["restart_required"])
                for s in states
            )
            print(
                json.dumps(
                    {
                        "status": "error" if failed else "ok",
                        "action": args.action,
                        "processes": states,
                    }
                )
            )
            if failed:
                sys.exit(1)
    except RuntimeFailure as error:
        print(json.dumps({"status": "error", "code": str(error)}))
        sys.exit(1)
    except (OSError, ValueError, subprocess.SubprocessError):
        print(json.dumps({"status": "error", "code": "RUNTIME_CONFIGURATION_OR_SYSTEM_ERROR"}))
        sys.exit(1)


if __name__ == "__main__":
    main()
