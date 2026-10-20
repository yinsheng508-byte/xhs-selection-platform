"""Natural-language entry adapter; no long-running loop under a request lock."""

import json
import os
import socket
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from xhs_platform.catalog.api import CollectionTask
from xhs_platform.contracts.core import CoreError, digest, normalize_keyword
from xhs_platform.mobile.campaign.pacing import Timing
from xhs_platform.mobile.campaign.state import CampaignState


class CampaignOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")
    collector_config: Path | None = None
    total_target: int | None = Field(default=None, ge=1, le=100000, strict=True)
    min_sales: int = Field(default=50, ge=10, strict=True)
    qualification_rule: str = "sales"
    pacing: Timing = Field(default_factory=Timing)


def store_for(service, campaign_id):
    store = CampaignState(service.state.root, campaign_id)
    if store.read()["database"] != service.configuration().expected_database:
        raise CoreError("CAMPAIGN_DATABASE_MISMATCH", "validation")
    return store


def launch(service, config_path):
    if getattr(service, "campaign_launcher", None):
        return service.campaign_launcher(config_path)
    from xhs_platform.core.runtime import Runtime, RuntimeFailure
    try:
        runtime = Runtime(Path(__file__).resolve().parents[3])
        if runtime.settings.expected_database != service.configuration().expected_database:
            raise CoreError("CAMPAIGN_DATABASE_MISMATCH", "validation")
        job = runtime.job("collector")
        # Never stop/replace an occupied checkout's collector for a new activity.
        if job["loaded"] and not job["alive"]:
            old = runtime.owned_plist("collector")
            if old["EnvironmentVariables"].get("XHS_COLLECTOR_CONFIG_PATH") != str(config_path):
                raise CoreError("COLLECTOR_MAINTENANCE_REQUIRED", "conflict")
            runtime.collector_config = config_path
            if old != runtime.spec("collector"):
                raise CoreError("COLLECTOR_VERSION_CHANGED", "conflict")
            result = runtime.launch("kickstart", f"{runtime.domain}/{runtime.label('collector')}")
            if result.returncode:
                raise CoreError("CAMPAIGN_START_FAILED", "technical")
            return {"status": "start_requested"}
        return {"runtime": runtime.start(collector_config=config_path, collector_only=True)}
    except RuntimeFailure:
        raise CoreError("CAMPAIGN_RUNTIME_UNAVAILABLE", "technical") from None


def create(service, request):
    params = dict(request.params)
    options = CampaignOptions.model_validate(params.pop("campaign"))
    if options.qualification_rule not in ("sales", "ppt"):
        raise CoreError("CAMPAIGN_RULE_UNSUPPORTED", "validation")
    words = params.pop("keywords", None)
    if words is None and "keyword" in params:
        words = [params.pop("keyword")]
    if not isinstance(words, list) or not 1 <= len(words) <= 2000:
        raise CoreError("KEYWORDS_REQUIRED", "validation")
    words = list({normalize_keyword(word): word for word in words}.values())
    config_path = options.collector_config or os.environ.get("XHS_COLLECTOR_CONFIG_PATH")
    if not config_path:
        raise CoreError("CAMPAIGN_DEVICE_CONFIG_REQUIRED", "validation")
    config_path = Path(config_path).absolute()
    config = json.loads(config_path.read_text())
    if ("devices" in config or config.get("campaign_state") or not config.get("device_id")
            or not config.get("serial") or not config.get("allow_temporary_proxy")):
        raise CoreError("CAMPAIGN_DEVICE_CONFIG_INVALID", "validation")
    expected_api = f"http://127.0.0.1:{service.configuration().api_port}"
    if config.get("api_url", "http://127.0.0.1:18000") != expected_api:
        raise CoreError("CAMPAIGN_API_MISMATCH", "validation")
    for key, default in (("target", 400), ("max_runtime_seconds", 480),
                         ("max_operations", 600), ("max_swipes", 200)):
        params.setdefault(key, default)
        if type(params[key]) is int and params[key] > default:
            raise CoreError("CAMPAIGN_BUDGET_EXCEEDED", "validation")
    params.setdefault("detail_policy", "list_only")
    if params["detail_policy"] != "list_only":
        raise CoreError("CAMPAIGN_LIST_ONLY_REQUIRED", "validation")
    # Validate before persisting an activity; campaign fields never leak into old contracts.
    body = CollectionTask.model_validate(params | {"task_type": "collect_goods", "keywords": [words[0]],
        "idempotency_key": "campaign-validate"})
    params = body.model_dump(mode="json", exclude={"keywords", "idempotency_key", "execution_target"})
    campaign_id = digest([request.request_id, service.configuration().expected_database])
    store = CampaignState(service.state.root, campaign_id)
    with service.state.lock("campaign-create", campaign_id):
        if not store.path.exists():
            value = {"campaign_id": campaign_id, "database": service.configuration().expected_database,
                "keywords": words, "params": params, "options": options.model_dump(mode="json", exclude={"collector_config"}),
                "device_id": config["device_id"], "serial": config["serial"],
                "host_id": config.get("host_id", socket.gethostname()), "index": 0,
                "records": [], "task_ids": [], "phase": "preparing", "qualified": 0,
                "qualified_ids": [], "completed_batches": 0, "config": config}
            store.write(value)
            store.control("resume", request.request_id)
        runtime_config = store.path.with_suffix(".collector.json")
        config["campaign_state"] = str(store.path)
        service.state.write("campaign-configs", campaign_id, config)
        # Runtime's existing authority requires an explicit private collector config.
        from xhs_platform.mobile.capture.proxy import atomic_json
        atomic_json(runtime_config, config)
    started = launch(service, runtime_config)
    service.bind(request, campaign_id=campaign_id, task_ids=store.read()["task_ids"], selection_id=None)
    return {"campaign_id": campaign_id, "task_ids": store.read()["task_ids"],
            "execution_state": store.read()["phase"], "startup": started}


def control(service, request):
    store = store_for(service, request.params["campaign_id"])
    operation = request.params.get("operation")
    intent = store.control(operation, request.request_id)
    startup = None
    if operation == "resume":
        startup = launch(service, store.path.with_suffix(".collector.json"))
    return {"campaign_id": store.id, "control": intent, "acknowledged":
            store.read().get("control_revision") == intent["revision"], "startup": startup}


def progress(service, request):
    from xhs_platform.mobile.campaign.summary import compact, freshness
    store = store_for(service, request.params["campaign_id"])
    value = store.read()
    result = compact(value)
    result["health"] = freshness(value, store.path.with_suffix(".collector.json"))
    result["control"] = {"requested": store.intent(), "acknowledged":
        value.get("control_revision") == store.intent().get("revision")}
    return {"campaign": result}
