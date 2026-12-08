"""Note-local values; compatible with G02's bounded session and delivery primitives."""

from dataclasses import asdict, dataclass, field
from urllib.parse import parse_qsl, urlsplit

from xhs_platform.mobile.capture.models import CaptureError, Context, Request, text, valid_time

LIST_HOST = "so.xiaohongshu.com"
LIST_HOSTS = frozenset({LIST_HOST, "so.rnote.com", "edith.xiaohongshu.com", "edith.rnote.com"})
LIST_PATH = "/api/sns/v10/search/notes"
PARSER_VERSION = "notes-search-v10-1"


@dataclass(frozen=True)
class NoteContext(Context):
    page_type: str = "search_notes_results"

    def __post_init__(self):
        for name in ("agent_id", "device_id", "task_id", "shard_id", "attempt_id", "keyword_id"):
            if text(getattr(self, name), 256) is None:
                raise CaptureError("invalid_context", "validation")
        if (
            not text(self.keyword, 1024)
            or self.sort_type != "general"
            or self.page_type != "search_notes_results"
        ):
            raise CaptureError("invalid_context", "validation")


@dataclass(frozen=True)
class NoteRequest(Request):
    transport_host: str = LIST_HOST

    @property
    def safe_url(self):
        return "https://" + self.transport_host + LIST_PATH

    @classmethod
    def from_url(cls, url, started_at, method="GET"):
        try:
            parsed = urlsplit(url)
            if (
                parsed.scheme != "https"
                or parsed.hostname not in LIST_HOSTS
                or parsed.path != LIST_PATH
                or method != "GET"
                or parsed.port not in (None, 443)
                or parsed.username
                or parsed.password
                or parsed.fragment
            ):
                return None
            pairs = [
                (k, v)
                for k, v in parse_qsl(parsed.query, keep_blank_values=True, max_num_fields=100)
                if k in {"keyword", "search_id", "page", "page_size", "sort"}
            ]
            params = dict(pairs)
            valid = (
                len(params) == len(pairs)
                and valid_time(started_at)
                and text(params.get("keyword"), 1024) is not None
                and text(params.get("search_id"), 1024) is not None
                and params.get("page", "").isascii()
                and params.get("page", "").isdigit()
                and len(params["page"]) < 19
                and int(params["page"]) > 0
                and params.get("sort", "") in {"", "general"}
            )
            # G02 canonical general is the empty sort; no product sort is used for notes.
            params["sort"] = ""
            return cls(tuple(sorted(params.items())), started_at, valid, parsed.hostname)
        except (ValueError, TypeError):
            return None


@dataclass(frozen=True)
class Note:
    note_id: str
    fields: dict = field(default_factory=dict)
    raw_text: dict = field(default_factory=dict)
    precision: dict = field(default_factory=dict)
    detail: dict | None = None
    product_signal: bool = False

    def public(self):
        result = asdict(self)
        if self.detail is None:
            result.pop("detail")
        return result


@dataclass(frozen=True)
class NotePage:
    notes: tuple[Note, ...] = ()
    parse_status: str = "success"
    complete: bool = True
    rejected_rows: int = 0
    ignored_rows: int = 0
    error: str | None = None
    parser_version: str = PARSER_VERSION
    event_type: str = "notes_list_parsed"

    @property
    def goods(self):
        # G02 Coordinator only uses this internal row-count/fingerprint interface.
        return self.notes

    @property
    def accepted(self):
        return self.parse_status == "success" and self.complete

    def public(self):
        return {
            "notes": [n.public() for n in self.notes],
            "parse_status": self.parse_status,
            "page_complete": self.complete,
            "rejected_rows": self.rejected_rows,
            "ignored_rows": self.ignored_rows,
            "error": self.error,
            "parser_version": self.parser_version,
            "protocol_eof": "unknown",
        }
