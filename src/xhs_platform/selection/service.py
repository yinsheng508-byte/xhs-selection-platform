"""Deterministic commands; the AI interprets language, existing workers execute."""

import os
import time
from pathlib import Path
from typing import Literal
from uuid import UUID

import httpx
from pydantic import BaseModel, ConfigDict, Field

from xhs_platform.catalog.api import CollectionTask
from xhs_platform.contracts.core import CoreError, Error, digest, normalize_keyword
from xhs_platform.core.config import load_settings
from xhs_platform.mobile.shops.api import ShopRequest
from xhs_platform.selection.state import State

ROOT = Path(__file__).resolve().parents[3]
COMMANDS = {
    "collect_goods": ("采集商品", "按关键词采商品；默认每词200个、综合排序"),
    "collect_notes": ("采集笔记", "按关键词采创作参考；默认100条、详情最多20条"),
    "collect_shop": ("采集店铺", "按明确店铺或商品定位采店；默认100个商品"),
    "export": ("导出数据", "按任务或选择导出CSV/JSON"),
    "query": ("查询数据", "只读查询商品、笔记、店铺"),
    "research": ("选品研究", "沿用原联网研究五章规范"),
    "survey": ("选品调研", "沿用原清洗评分及候选规则"),
    "analysis": ("选品分析", "沿用原逐品七章及汇总规范"),
    "monitor_add": ("加入监控", "明确选择加入名单，店铺需明确包含"),
    "monitor_update": ("更新监控", "创建一轮监控任务；空名单不执行"),
    "network_recover": ("网络恢复", "目标模拟器安全停采并恢复直连"),
    "results": ("采集结果", "查看进度、最近任务或本次已确认结果"),
    "rankings": ("查看榜单", "只读商品日增、店铺日增、低粉高销榜"),
}


PARAMETERS = {
    "query": {
        "kind",
        "filters",
        "keyword_id",
        "task_id",
        "task_ids",
        "selection_id",
        "offset",
        "limit",
    },
    "results": {
        "kind",
        "filters",
        "keyword_id",
        "task_id",
        "task_ids",
        "selection_id",
        "offset",
        "limit",
        "view",
    },
    "export": {"kind", "task_id", "task_ids", "selection_id", "format"},
    "monitor_add": {
        "links",
        "selection_id",
        "task_id",
        "include_shops",
        "add_reason",
        "preview_only",
    },
    "monitor_update": {"targets", "use_context"},
    "rankings": {"name", "filters"},
    "network_recover": {"device_id", "serial", "adb_path"},
    "control": {"task_id", "task_ids", "operation", "campaign_id"},
}
for _name in ("query", "results", "export"):
    PARAMETERS[_name].add("campaign_id")


class Request(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    request_id: str = Field(min_length=1, max_length=256)
    action: Literal[
        "menu",
        "collect_goods",
        "collect_notes",
        "collect_shop",
        "export",
        "query",
        "research",
        "survey",
        "analysis",
        "monitor_add",
        "monitor_update",
        "network_recover",
        "results",
        "rankings",
        "control",
    ]
    context_key: str | None = Field(default=None, min_length=1, max_length=256)
    params: dict = Field(default_factory=dict)
    wait_seconds: int = Field(default=0, ge=0, le=30, strict=True)


class Service:
    def __init__(self, *, settings=None, client=None, state_root=None):
        self.settings = settings
        self.client = client
        self.state = State(state_root or ROOT / "data/selection")

    def configuration(self):
        if self.settings is None:
            self.settings = (
                load_settings(env_file=ROOT / ".env")
                if not os.environ.get("XHS_ENV_FILE")
                else load_settings()
            )
        return self.settings

    def api(self, method, path, body=None, params=None):
        settings = self.configuration()
        owned = self.client is None
        client = self.client or httpx.Client(
            base_url=f"http://127.0.0.1:{settings.api_port}", trust_env=False, timeout=10
        )
        try:
            health = client.get("/health")
            if (
                health.status_code != 200
                or health.json().get("database", {}).get("database") != settings.expected_database
            ):
                raise CoreError("API_DATABASE_NOT_READY", "technical")
            result = client.request(method, path, json=body, params=params)
            value = result.json()
            if result.status_code >= 400:
                error = Error.model_validate(value.get("error", {})).model_dump()
                raise CoreError(**error)
            return value
        except (httpx.HTTPError, ValueError):
            raise CoreError("API_UNAVAILABLE", "technical") from None
        finally:
            if owned:
                client.close()

    def context(self, request):
        receipt = self.state.read("requests", request.request_id)
        value = receipt.get(
            "context",
            self.state.read("contexts", request.context_key) if request.context_key else {},
        )
        if value and value.get("database") != self.configuration().expected_database:
            raise CoreError("CONTEXT_DATABASE_MISMATCH", "validation")
        return value

    def bind(self, request, **values):
        self.context(request)
        self.state.bind(
            request.context_key, database=self.configuration().expected_database, **values
        )

    def task_ids(self, request):
        params = request.params
        if params.get("campaign_id"):
            from xhs_platform.selection.campaign import store_for
            ids = store_for(self, params["campaign_id"]).read()["task_ids"]
            if not ids:
                raise CoreError("CAMPAIGN_NO_TASKS", "validation")
            return ids
        ids = params.get("task_ids") or ([params["task_id"]] if params.get("task_id") else None)
        ids = ids or self.context(request).get("task_ids")
        if not ids:
            raise CoreError("TASK_REFERENCE_REQUIRED", "validation")
        if not isinstance(ids, list) or len(ids) > 20:
            raise CoreError("INVALID_TASK_REFERENCE", "validation")
        return [str(UUID(str(value))) for value in ids]

    def run(self, request: Request):
        if request.action == "menu":
            return {
                "status": "ok",
                "commands": [
                    {"command": "/" + name, "action": action, "description": description}
                    for action, (name, description) in COMMANDS.items()
                ],
                "usage": "指令后直接说明对象、数量及条件；缺必要对象时只补问该项。",
            }
        if request.action in PARAMETERS and set(request.params) - PARAMETERS[request.action]:
            raise CoreError("UNSUPPORTED_PARAMETER", "validation")
        if request.params.get("task_id") and request.params.get("task_ids"):
            raise CoreError("AMBIGUOUS_SCOPE", "validation")
        if request.params.get("campaign_id") and any(
            request.params.get(k) for k in ("task_id", "task_ids", "selection_id")
        ):
            raise CoreError("AMBIGUOUS_SCOPE", "validation")
        settings = self.configuration()
        fingerprint = digest(
            [
                request.action,
                request.params,
                request.context_key,
                settings.expected_database,
                settings.api_port,
            ]
        )
        with self.state.lock("requests", request.request_id):
            saved = self.state.read("requests", request.request_id)
            if saved and saved["digest"] != fingerprint:
                raise CoreError("IDEMPOTENCY_CONFLICT", "conflict")
            if saved.get("result"):
                replay = saved["result"] | {"replayed": True}
                if replay.get("campaign_id"):
                    from xhs_platform.selection.campaign import store_for
                    live = store_for(self, replay["campaign_id"]).read()
                    return replay | {"task_ids": live["task_ids"], "execution_state": live["phase"]}
                if request.action in ("research", "survey", "analysis") and replay.get("run_id"):
                    from xhs_platform.reports.runs.files import read_json
                    from xhs_platform.reports.runs.lifecycle import verify_report_files

                    run = Path(replay["path"])
                    state = read_json(run / "run.json")
                    if state["status"] in ("completed", "register_pending"):
                        verified = verify_report_files(run)
                        replay.update(
                            execution_state=state["status"],
                            report_path=verified["path"],
                            report_sha256=verified["report_sha256"],
                            next_action="报告已完成"
                            if state["status"] == "completed"
                            else "仅补retry-register，不重写正文",
                        )
                if request.action in ("collect_goods", "collect_notes", "collect_shop"):
                    replay["tasks"] = [
                        self.api("GET", "/api/v1/tasks/" + str(i)) for i in replay["task_ids"]
                    ]
                    replay["execution_state"] = (
                        replay["tasks"][0]["status"] if len(replay["tasks"]) == 1 else "group"
                    )
                return replay
            saved = saved or {"digest": fingerprint, "steps": {}, "context": self.context(request)}
            self.state.write("requests", request.request_id, saved)

            def step(key, operation):
                if key not in saved["steps"]:
                    saved["steps"][key] = operation()
                    self.state.write("requests", request.request_id, saved)
                return saved["steps"][key]

            if request.action in ("collect_goods", "collect_notes", "collect_shop"):
                if request.params.get("campaign") is not None:
                    if request.action != "collect_goods":
                        raise CoreError("CAMPAIGN_GOODS_ONLY", "validation")
                    from xhs_platform.selection.campaign import create
                    result = create(self, request)
                else:
                    result = self.collect(request, step)
            elif request.action == "control" and request.params.get("campaign_id"):
                from xhs_platform.selection.campaign import control
                result = control(self, request)
            elif (request.action == "results" and request.params.get("campaign_id")
                  and request.params.get("view", "progress") == "progress"):
                from xhs_platform.selection.campaign import progress
                result = progress(self, request)
            elif request.action == "control":
                ids = self.task_ids(request)
                if len(ids) != 1:
                    raise CoreError("TASK_REFERENCE_AMBIGUOUS", "validation")
                action = request.params.get("operation")
                if action not in ("pause", "resume", "cancel", "retry-failed"):
                    raise CoreError("INVALID_TASK_ACTION", "validation")
                result = self.api(
                    "POST", f"/api/v1/tasks/{ids[0]}:{action}", {"human_cleared": False}
                )
            elif request.action == "results" and request.params.get("view") == "progress":
                result = {
                    "tasks": [
                        self.api("GET", "/api/v1/tasks/" + str(i)) for i in self.task_ids(request)
                    ]
                }
            else:
                result = self.dispatch(request, step)
            result = {
                "request_id": request.request_id,
                "action": request.action,
                "status": "ok",
            } | result
            # Read commands must always read current state, rather than cache stale progress.
            if request.action not in ("menu", "results", "query", "rankings", "network_recover"):
                saved["result"] = result
                self.state.write("requests", request.request_id, saved)
            return result

    def collect(self, request, step):
        params = dict(request.params)
        all_ids = []
        if request.action == "collect_shop":
            if "entries" not in params:
                entry = {k: params.pop(k) for k in ("seller_id", "goods_id", "link") if k in params}
                params["entries"] = [entry]
            body = ShopRequest.model_validate(
                params | {"idempotency_key": "selection:" + digest([request.request_id, 0])}
            )
            value = step(
                "shop",
                lambda: self.api(
                    "POST", "/api/v1/collection/shops:enqueue", body.model_dump(mode="json")
                ),
            )
            all_ids.append(value["task_id"])
        else:
            words = params.pop("keywords", None)
            if words is None and "keyword" in params:
                words = [params.pop("keyword")]
            if not isinstance(words, list) or not words or len(words) > 2000:
                raise CoreError("KEYWORDS_REQUIRED", "validation")
            words = list({normalize_keyword(word): word for word in words}.values())
            bodies = []
            for offset in range(0, len(words), 100):
                values = params | {
                    "task_type": request.action,
                    "keywords": words[offset : offset + 100],
                    "idempotency_key": "selection:" + digest([request.request_id, offset]),
                }
                if request.action == "collect_notes":
                    values["detail_top"] = min(
                        values.get("detail_top", 20), values.get("target") or 100
                    )
                bodies.append(CollectionTask.model_validate(values).model_dump(mode="json"))
            for index, body in enumerate(bodies):
                value = step(
                    str(index), lambda body=body: self.api("POST", "/api/v1/collection/tasks", body)
                )
                all_ids.append(value["task_id"])
        self.bind(request, task_ids=all_ids, selection_id=None)
        tasks = [self.api("GET", "/api/v1/tasks/" + str(i)) for i in all_ids]
        deadline = time.monotonic() + request.wait_seconds
        while (
            request.wait_seconds
            and any(t["status"] in ("pending", "leased", "running", "retry_wait") for t in tasks)
            and time.monotonic() < deadline
        ):
            time.sleep(min(1, max(0, deadline - time.monotonic())))
            tasks = [self.api("GET", "/api/v1/tasks/" + str(i)) for i in all_ids]
        return {
            "task_ids": all_ids,
            "tasks": tasks,
            "execution_state": tasks[0]["status"] if len(tasks) == 1 else "group",
            "note": "任务由现有Worker执行；已建单不等于采集完成。",
        }

    def dispatch(self, request, step):
        if request.action in ("query", "results"):
            from xhs_platform.selection.queries import read

            return read(self, request)
        if request.action == "network_recover":
            from xhs_platform.selection.network import recover

            return recover(self, request, step)
        if request.action in ("monitor_add", "monitor_update", "rankings"):
            from xhs_platform.selection.monitor import add, rankings, update

            if request.action == "rankings":
                return rankings(self, request)
            try:
                return (add if request.action == "monitor_add" else update)(self, request, step)
            except CoreError as exc:
                completed = self.state.read("requests", request.request_id).get("steps", {})
                exc.error.target = {
                    "completed_steps": list(completed),
                    "completed_runs": [
                        value
                        for value in completed.values()
                        if isinstance(value, dict) and value.get("task_id")
                    ],
                    "completed_batches": [
                        value for key, value in completed.items() if key.startswith("commit:")
                    ],
                }
                raise
        if request.action in ("research", "survey", "analysis"):
            from xhs_platform.selection.reports import report

            return report(self, request, step)
        if request.action == "export":
            from xhs_platform.selection.exports import export

            return export(self, request, step)
        raise CoreError("COMMAND_NOT_READY", "technical")
