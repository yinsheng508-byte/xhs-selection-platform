"""Reuse G02 decoding; bounded Brotli is only imported in the optional sidecar."""

from xhs_platform.mobile.capture.models import CaptureError
from xhs_platform.mobile.capture.parser import DEFAULTS, decode


def decode_note(raw, encoding="identity", budgets=DEFAULTS):
    if encoding != "br":
        return decode(raw, encoding, budgets)
    if not isinstance(raw, bytes) or len(raw) > budgets.body_bytes:
        raise CaptureError("body_budget")
    try:
        import brotli
    except ImportError:
        raise CaptureError("unsupported_encoding") from None

    dec = brotli.Decompressor()
    out = bytearray()
    try:
        piece = dec.process(raw, output_buffer_limit=min(65536, budgets.body_bytes + 1))
        while True:
            out.extend(piece)
            if len(out) > budgets.body_bytes:
                raise CaptureError("body_budget")
            if dec.is_finished():
                break
            if dec.can_accept_more_data():
                raise CaptureError("decode_failed")
            piece = dec.process(
                b"", output_buffer_limit=min(65536, budgets.body_bytes + 1 - len(out))
            )
    except brotli.error:
        raise CaptureError("decode_failed") from None
    return decode(bytes(out), "identity", budgets)
