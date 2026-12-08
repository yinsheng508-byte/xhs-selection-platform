"""Finite local MITM child, request-time stamps and safe route projections."""

import asyncio
import json
import os
import socket
import subprocess
import sys
import time
import uuid
from collections import deque
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from .models import RankingError
from .process import process_info
from .redaction import clean
from .store import atomic_json

RANK = "/app_api/edith/business/data/note/user/rank/v2/list"
SEARCH = "/api/sns/v3/search/user"
POSTED = "/api/sns/v4/note/user/posted"
SHOP = "/api/store/guide/components/vision/core/shop"
HEADER = "/api/store/guide/components/shop_top_region"
ROUTES = {
    ("ark.xiaohongshu.com", "POST", RANK): "ranking",
    ("edith.xiaohongshu.com", "GET", SEARCH): "search",
    ("edith.xiaohongshu.com", "GET", POSTED): "posted",
    ("mall.xiaohongshu.com", "POST", HEADER): "header",
    ("mall.xiaohongshu.com", "POST", SHOP): "goods",
    ("mall.xiaohongshu.com", "POST", SHOP + "/loadmore"): "goods",
}


def request_info(host, method, path, query, body):
    kind = ROUTES.get((host, method, path))
    if not kind:
        return None
    try:
        if kind == "ranking":
            value = json.loads(body)
            if (
                value.get("noteType") != 0
                or value.get("sortBy") != 4
                or value.get("isSelf") is not False
            ):
                return None
            params = {
                k: value.get(k) for k in ("pageNo", "pageSize", "noteType", "sortBy", "isSelf")
            }
        elif kind in {"search", "posted"}:
            params = {
                k: v[0]
                for k, v in parse_qs(query).items()
                if k in {"keyword", "user_id", "page", "page_size"} and len(v) == 1
            }
        else:
            form = parse_qs(body)
            value = json.loads(form["res"][0]) if "res" in form else json.loads(body)
            common = value.get("common_param", value.get("commonParam", {}))
            params = {"seller_id": common.get("seller_id", common.get("sellerId"))}
            if kind == "goods":
                component = value.get("component_param", value.get("componentParam", {}))
                cards = component.get(
                    "mix_card_component_param", component.get("mixCardComponentParam", [])
                )
                if len(cards) != 1:
                    return None
                params.update(
                    sort_type=cards[0].get("sort_type", cards[0].get("sortType")),
                    platform_page=cards[0].get("pageParam", {}).get("page", 0),
                )
        return {"kind": kind, "params": params, "host": host, "path": path, "method": method}
    except (ValueError, KeyError, TypeError, IndexError):
        return None


def matches(info, context):
    if not context.get("active"):
        return False
    kind, p, stage = info["kind"], info["params"], context.get("stage")
    if kind == "ranking":
        return stage == "ranking"
    if kind == "search":
        return stage == "identity" and p.get("keyword") == context.get("user_id")
    if kind == "posted":
        return stage == "profile" and p.get("user_id") == context.get("user_id")
    if kind == "header":
        return stage == "profile" and bool(context.get("user_id"))
    return (
        stage == "sales_top3"
        and p.get("seller_id") == context.get("seller_id")
        and p.get("sort_type") == "sales_qty"
        and type(p.get("platform_page")) is int
        and 0 <= p["platform_page"] <= 3
        and ("platform_page" not in context or p["platform_page"] == context["platform_page"])
    )


def next_pages(data):
    """Distill observed Vision continuation instructions; drop the rest of res."""
    flow = data.get("module", {}).get("vision_waterflow_layout#SHOP_WATER_FLOW_LAYOUT", {})
    pages = []
    for event in flow.get("events", []):
        if (
            event.get("event_type") != "vision_insert"
            or event.get("event_code") != "vision_waterflow_loadmore"
        ):
            continue
        route = event.get("event_params", {})
        if (route.get("host"), route.get("method"), route.get("path")) != (
            "mall",
            "POST",
            SHOP + "/loadmore",
        ):
            continue
        try:
            value = json.loads(event.get("custom_info", {})["res"])
            common = value.get("commonParam", value.get("common_param", {}))
            component = value.get("componentParam", value.get("component_param", {}))
            cards = component.get(
                "mixCardComponentParam", component.get("mix_card_component_param", [])
            )
            if len(cards) != 1:
                continue
            card = cards[0]
            pages.append(
                {
                    "seller_id": common.get("sellerId", common.get("seller_id")),
                    "sort_type": card.get("sortType", card.get("sort_type")),
                    "page": card.get("pageParam", {}).get("page"),
                    "page_size": card.get("pageParam", {}).get("pageSize"),
                }
            )
        except (ValueError, TypeError, KeyError):
            continue
    return pages


def project_body(kind, body):
    """Never persist full App traffic, request headers or nested event tracking blobs."""
    data = body.get("data")
    result = {"success": body.get("success"), "code": body.get("code", 0)}
    if not isinstance(data, dict):
        return dict(result, data={})
    if kind == "ranking":
        rows = data.get("dataList")
        result["data"] = {
            "total": data.get("total"),
            "dataList": [
                {
                    k: row.get(k)
                    for k in (
                        "rank",
                        "userId",
                        "userNickname",
                        "userFansNum",
                        "userAvatar",
                        "topDataMetrics",
                        "isLiving",
                        "liveId",
                    )
                }
                for row in rows
                if isinstance(row, dict)
            ]
            if isinstance(rows, list)
            else None,
        }
    elif kind == "search":
        users = data.get("users")
        result["data"] = {
            "users": [
                {k: u.get(k) for k in ("id", "name", "red_id", "sub_title", "link")}
                for u in users
                if isinstance(u, dict)
            ]
            if isinstance(users, list)
            else None
        }
    elif kind == "posted":
        # Identity is proven in the request parameters, not by collecting incidental notes.
        result["data"] = {}
    elif kind == "header":
        components = []
        for c in data.get("components", []):
            rows = []
            for r in c.get("component_data", {}).get("componentVOList", []):
                if "baseSellerInfo" in r:
                    b = r["baseSellerInfo"]
                    rows.append(
                        {
                            "baseSellerInfo": {
                                k: b.get(k) for k in ("sellerId", "sellerName", "salesQuantity")
                            },
                            "userInfo": {"fansCnt": r.get("userInfo", {}).get("fansCnt")},
                        }
                    )
            components.append({"component_data": {"componentVOList": rows}})
        result["data"] = {"components": components}
    elif kind == "goods":
        modules = {}
        for key, card in data.get("module", {}).items():
            protocol = {
                "component_key": card.get("component_key"),
                "control_params": {
                    "is_load_more_end": card.get("control_params", {}).get("is_load_more_end")
                },
            }
            if key.startswith("generic_double_column_item_card#"):
                c = card.get("content", {})
                b = c.get("baseInfo", {})
                modules[key] = {
                    **protocol,
                    "content": {
                        "baseInfo": {
                            k: b[k]
                            for k in ("skuId", "itemId", "title", "link", "sellerId", "image")
                            if k in b
                        },
                        "marketingInfo": {
                            "priceInfo": {
                                "expectedPrice": c.get("marketingInfo", {})
                                .get("priceInfo", {})
                                .get("expectedPrice", {})
                            }
                        },
                        "tagStrategyMap": {
                            "after_price": [
                                {
                                    "tag_ext_info": {"sold": t.get("tag_ext_info", {}).get("sold")},
                                    "tag_content": {
                                        "content": t.get("tag_content", {}).get("content")
                                    },
                                }
                                for t in c.get("tagStrategyMap", {}).get("after_price", [])
                            ]
                        },
                    },
                }
            else:
                modules[key] = protocol  # Keep explicit end marker, never nested event tracking.
        result["data"] = {
            "module": modules,
            "hierarchy": data.get("hierarchy", {}),
            "pagination": {"next_pages": next_pages(data)},
        }
    return clean(result)


class Addon:
    def __init__(self, directory):
        self.directory, self.count = Path(directory), 0

    def request(self, flow):
        req = flow.request
        if len(req.raw_content or b"") > 131072:
            return
        info = request_info(
            req.host,
            req.method,
            urlsplit(req.url).path,
            urlsplit(req.url).query,
            req.get_text(strict=False),
        )
        if info:
            try:
                context = json.loads((self.directory / "capture-context.json").read_text())
                if matches(info, context):
                    flow.metadata["rank_capture"] = {
                        "request": info,
                        "context": context,
                        "request_at": time.time(),
                    }
            except (OSError, ValueError):
                pass

    def response(self, flow):
        stamp = flow.metadata.get("rank_capture")
        if not stamp or self.count >= 2000:
            return
        response = flow.response
        raw = response.get_content(strict=False) or b""
        if len(raw) > 2_000_000:
            return
        try:
            # Access failures may be HTML. Preserve only the status, never the page.
            body = {} if response.status_code in {401, 403, 461, 471} else json.loads(raw)
            if not isinstance(body, dict):
                return
            event = stamp | {
                "http_status": response.status_code,
                "captured_at": time.time(),
                "body": project_body(stamp["request"]["kind"], body),
            }
            path = self.directory / "capture-events.ndjson"
            if path.exists() and path.stat().st_size > 64_000_000:
                return
            fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
            with os.fdopen(fd, "a") as out:
                out.write(json.dumps(clean(event), ensure_ascii=False) + "\n")
            self.count += 1
        except (ValueError, TypeError, AttributeError):
            return

    def error(self, flow):
        if flow.request.host.endswith(".xiaohongshu.com"):
            with (self.directory / "transport-diagnostics.ndjson").open("a") as out:
                out.write(
                    json.dumps(
                        {
                            "host": flow.request.host,
                            "path": urlsplit(flow.request.url).path,
                            "kind": "transport_error",
                            "at": time.time(),
                        }
                    )
                    + "\n"
                )


async def serve(directory, port):
    from mitmproxy.options import Options
    from mitmproxy.tools.dump import DumpMaster

    options = Options(
        listen_host="127.0.0.1",
        listen_port=port,
        confdir=os.environ.get("XHS_RANK_CONFDIR", str(Path.home() / ".mitmproxy")),
        allow_hosts=[r".*\.xiaohongshu\.com(:\d+)?"],
    )
    master = DumpMaster(options, with_termlog=False, with_dumper=False)
    master.addons.add(Addon(directory))
    await master.run()


class Capture:
    def __init__(self, directory, run_id, generation, stop_check=lambda: False):
        self.directory, self.run_id, self.generation = Path(directory), run_id, generation
        self.stop_check, self.pending = stop_check, deque(maxlen=200)
        self.offset, self.buffer = 0, ""
        self.child, self.context = None, {}
        self.port = None

    def begin(self, stage, **targets):
        self.context = {
            "active": True,
            "run_id": self.run_id,
            "generation": self.generation,
            "action_id": uuid.uuid4().hex,
            "stage": stage,
            **targets,
        }
        self.pending.clear()
        atomic_json(self.directory / "capture-context.json", self.context)

    def start(self):
        confdir = Path(os.environ.get("XHS_RANK_CONFDIR", Path.home() / ".mitmproxy"))
        python = Path(os.environ.get("XHS_RANK_CAPTURE_PYTHON", sys.executable))
        if not (confdir / "mitmproxy-ca-cert.pem").is_file():
            raise RankingError("CAPTURE_CA_NOT_CONFIGURED", human=True)
        if not python.is_file():
            raise RankingError("CAPTURE_RUNTIME_UNAVAILABLE", human=True)
        path = self.directory / "capture-events.ndjson"
        self.offset = path.stat().st_size if path.exists() else 0
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            self.port = sock.getsockname()[1]
        self.begin("preflight")
        self.child = subprocess.Popen(
            [str(python), "-m", __name__, str(self.directory), str(self.port)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
        birth = process_info(self.child.pid)
        if not birth:
            raise RankingError("CAPTURE_CHILD_OWNERSHIP_UNKNOWN", human=True)
        atomic_json(
            self.directory / "capture-child.json",
            {
                "pid": self.child.pid,
                "start": birth["CreationDate"],
            },
        )
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline:
            if self.child.poll() is not None:
                raise RankingError("CAPTURE_CHILD_EXITED")
            try:
                with socket.create_connection(("127.0.0.1", self.port), timeout=0.2):
                    return self.port
            except OSError:
                time.sleep(0.1)
        raise RankingError("CAPTURE_START_TIMEOUT")

    def poll(self):
        if self.stop_check():
            raise RankingError("STOP_REQUESTED")
        if self.child and self.child.poll() is not None:
            raise RankingError("CAPTURE_CHILD_EXITED")
        path = self.directory / "capture-events.ndjson"
        if path.exists():
            with path.open() as stream:
                stream.seek(self.offset)
                self.buffer += stream.read()
                self.offset = stream.tell()
            lines = self.buffer.split("\n")
            self.buffer = lines.pop()
            for line in lines:
                try:
                    event = json.loads(line)
                    if event["context"] == self.context:
                        self.pending.append(event)
                except (ValueError, KeyError):
                    continue

    def wait(self, kind, timeout=18, platform_page=None):
        deadline = time.monotonic() + timeout
        while True:
            self.poll()
            for event in list(self.pending):
                if event["http_status"] in {401, 403, 461, 471}:
                    raise RankingError(
                        "APP_ACCESS_REQUIRES_HUMAN",
                        human=True,
                        details={"http_status": event["http_status"]},
                    )
                if event["request"]["kind"] == kind and (
                    platform_page is None
                    or event["request"]["params"].get("platform_page") == platform_page
                ):
                    self.pending.remove(event)
                    return event
            if time.monotonic() >= deadline:
                raise RankingError("RESPONSE_TIMEOUT", details={"kind": kind})
            time.sleep(0.15)

    def close(self):
        atomic_json(self.directory / "capture-context.json", {"active": False})
        if self.child and self.child.poll() is None:
            self.child.terminate()
            try:
                self.child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.child.kill()
                self.child.wait(timeout=3)
        return self.child is None or self.child.poll() is not None


if __name__ == "__main__":
    os.umask(0o077)
    asyncio.run(serve(sys.argv[1], int(sys.argv[2])))
