"""Note defaults reuse the mobile finite budget rather than sales qualification."""

from pydantic import Field

from xhs_platform.mobile.goods.budget import Limits


class NoteLimits(Limits):
    target: int = Field(default=100, ge=1, le=10000, strict=True)
    detail_top: int = Field(default=20, ge=0, le=100, strict=True)
