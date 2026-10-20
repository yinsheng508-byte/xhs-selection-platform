import time
import xml.etree.ElementTree as ET

from xhs_platform.contracts.core import CoreError, digest, normalize_keyword


EXCLUDED = {"历史记录", "搜索历史", "猜你想搜", "热搜", "搜索发现", "删除历史记录", "清空", "搜索"}


def parse(observation, seed):
    if observation.get("page", {}).get("page_type") != "search_input":
        raise CoreError("SUGGESTION_PAGE_MISMATCH", "technical")
    try:
        root = ET.fromstring(observation["xml"])
    except (ET.ParseError, KeyError):
        raise CoreError("SUGGESTIONS_UNAVAILABLE", "technical", retryable=True) from None
    inputs = [n.get("text", "") for n in root.iter("node") if "EditText" in n.get("class", "")]
    if len(inputs) != 1 or normalize_keyword(inputs[0].removeprefix("搜索, ")) != normalize_keyword(
        seed
    ):
        raise CoreError("SUGGESTION_SEED_MISMATCH", "conflict")
    containers = [
        n
        for n in root.iter("node")
        if any(c in n.get("class", "") for c in ("RecyclerView", "ListView"))
    ]
    values = []
    for container in containers:
        labels = [n.get("text", "") for n in container.iter("node") if n.get("text")]
        if any(label in EXCLUDED - {"搜索"} for label in labels):
            continue
        for label in labels:
            if label in EXCLUDED or "EditText" in container.get("class", ""):
                continue
            if normalize_keyword(seed) not in normalize_keyword(label):
                continue
            if label not in values:
                values.append(label)
    if not values:
        raise CoreError("SUGGESTIONS_UNAVAILABLE", "technical", retryable=True)
    if len(values) > 2000:
        raise CoreError("SUGGESTIONS_TOO_LARGE", "validation")
    return values


def collect(actions, seed):
    actions.step("app.open")
    if not actions.home():
        raise CoreError("SUGGESTION_ENTRY_UNAVAILABLE", "technical")
    actions.step("app.tap", selector={"description": "搜索"})
    actions.step("app.wait_for", condition={"page_type": "search_input"})
    actions.step("app.tap", selector={"className": "android.widget.EditText"})
    actions.step("app.input", selector={"className": "android.widget.EditText"}, text=seed)
    for _ in range(5):
        observation = actions.step("ui.dump")
        try:
            words = parse(observation, seed)
            return words, observation
        except CoreError as exc:
            if exc.error.code != "SUGGESTIONS_UNAVAILABLE":
                raise
            time.sleep(0.4)
    raise CoreError("SUGGESTIONS_UNAVAILABLE", "technical", retryable=True)


def enqueue_body(shard, words, observation, device_id):
    p = shard["payload_json"]
    key = digest(["suggestions", str(shard["id"])])
    return {
        "idempotency_key": key,
        "scope": p.get("expansion_scope", p["keyword"]),
        "target": p["target"],
        "max_runtime_seconds": p.get("max_runtime_seconds", 3600),
        "max_operations": p.get("max_operations", 2000),
        "max_swipes": p.get("max_swipes", 1000),
        "terms": [
            {
                "text": word,
                "source": {
                    "source_type": "platform_suggestion",
                    "source_ref": f"seed:{p['keyword_id']}:{key[:16]}",
                    "keyword_id": p["keyword_id"],
                },
                "metadata": {
                    "seed": p["keyword"],
                    "device_id": device_id,
                    "observation_id": observation["observation_id"],
                    "binding_id": observation["binding_id"],
                    "observed_at": observation["captured_at"],
                    "evidence_ref": observation.get("evidence"),
                    "reader_version": "suggestion-ui-1",
                },
            }
            for word in words
        ],
    }
