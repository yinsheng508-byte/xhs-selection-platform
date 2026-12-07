"""Short passive capture of one native goods detail identity response."""

import asyncio
import hashlib
import json
import os
import socket
import subprocess
import sys
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from xhs_platform.catalog.links import identity
from xhs_platform.contracts.core import CoreError
from xhs_platform.mobile.capture.proxy import ProxyLease, atomic_json, private_directory

HOST = "mall.xiaohongshu.com"
PATH = "/api/store/jpd/edith/detail/primary"


def seller_response(url, body, status):
    """Use one exact request SKU and the response's own matching common SKU."""
    try:
        parsed = urlsplit(url)
        sku = parse_qs(parsed.query, keep_blank_values=True, max_num_fields=40).get("sku_id", [])
        if (parsed.scheme != "https" or parsed.hostname != HOST or parsed.path != PATH
                or parsed.port not in (None, 443) or parsed.username or parsed.password
                or parsed.fragment or status != 200 or len(sku) != 1 or not identity(sku[0])
                or len(body) > 2_000_000):
            return None
        data = json.loads(body)["data"]["common"]
        if data.get("sku_id") != sku[0] or not identity(data.get("seller_id")):
            return None
        return {"goods_id": sku[0], "seller_id": data["seller_id"],
                "method": "goods_detail_primary_response_v1",
                "host": HOST, "path": PATH,
                "response_sha256": hashlib.sha256(body).hexdigest(),
                "captured_at": datetime.now(UTC).isoformat()}
    except (KeyError, TypeError, ValueError, AttributeError):
        return None


class Addon:
    def __init__(self, directory, goods_id):
        self.path = Path(directory) / "seller.json"
        self.goods_id = goods_id

    def response(self, flow):
        if flow.request.method != "GET" or not flow.response:
            return
        record = seller_response(flow.request.url, flow.response.content, flow.response.status_code)
        if record and record["goods_id"] == self.goods_id:
            if self.path.exists():
                old = json.loads(self.path.read_text())
                if old.get("seller_id") != record["seller_id"]:
                    atomic_json(self.path, {"conflict": True, "goods_id": self.goods_id})
            else:
                atomic_json(self.path, record)


async def serve(directory, goods_id, port, confdir):
    from mitmproxy.options import Options
    from mitmproxy.tools.dump import DumpMaster

    master = DumpMaster(Options(
        listen_host="127.0.0.1", listen_port=port, confdir=confdir,
        allow_hosts=[r"^mall\.xiaohongshu\.com(:443)?$"],
    ), with_termlog=False, with_dumper=False)
    master.addons.add(Addon(directory, goods_id))
    try:
        await asyncio.wait_for(master.run(), timeout=35)
    except TimeoutError:
        await master.shutdown()


class SellerProbe:
    def __init__(self, backend, *, interpreter, confdir, port, state_directory, goods_id):
        self.backend = backend
        self.interpreter = str(Path(interpreter).absolute())
        self.confdir = str(Path(confdir).resolve())
        self.port = port
        self.goods_id = goods_id
        self.directory = private_directory(
            Path(state_directory) / ("seller-" + uuid.uuid4().hex[:12])
        )
        self.lease = ProxyLease(backend, port, directory=state_directory)
        self.child = None

    def __enter__(self):
        if not Path(self.interpreter).is_file() or not identity(self.goods_id):
            raise CoreError("SELLER_PROBE_CONFIGURATION_INVALID", "validation")
        self.child = subprocess.Popen(
            [self.interpreter, "-m", __name__, str(self.directory), self.goods_id,
             str(self.port), self.confdir],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
        try:
            until = time.monotonic() + 12
            while time.monotonic() < until:
                if self.child.poll() is not None:
                    raise CoreError("SELLER_PROBE_CHILD_EXITED", "technical")
                with socket.socket() as sock:
                    if sock.connect_ex(("127.0.0.1", self.port)) == 0:
                        break
                time.sleep(0.1)
            else:
                raise CoreError("SELLER_PROBE_START_TIMEOUT", "technical")
            self.lease.acquire()
            self.lease.prepare("seller-" + self.goods_id)
            self.lease.activate()
            return self
        except BaseException:
            self.__exit__(None, None, None)
            raise

    def read(self, timeout=8):
        path = self.directory / "seller.json"
        until = time.monotonic() + timeout
        while time.monotonic() < until:
            if path.exists():
                record = json.loads(path.read_text())
                if record.get("conflict"):
                    raise CoreError("SELLER_ID_CONFLICT", "business")
                if record.get("goods_id") == self.goods_id and identity(record.get("seller_id")):
                    return record
                raise CoreError("SELLER_PROBE_INVALID", "technical")
            if self.child.poll() is not None:
                raise CoreError("SELLER_PROBE_CHILD_EXITED", "technical")
            time.sleep(0.15)
        return None

    def __exit__(self, _kind, _error, _traceback):
        restored = True
        try:
            if self.lease.record:
                restored = self.lease.recover()
        finally:
            self.lease.close()
            if self.child and self.child.poll() is None:
                self.child.terminate()
                try:
                    self.child.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    self.child.kill()
                    self.child.wait(timeout=3)
        if not restored:
            raise CoreError("SELLER_PROBE_CLEANUP_FAILED", "risk")


if __name__ == "__main__":
    asyncio.run(serve(sys.argv[1], sys.argv[2], int(sys.argv[3]), sys.argv[4]))
