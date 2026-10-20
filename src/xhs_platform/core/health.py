from typing import Literal, Self

from pydantic import BaseModel, model_validator


class DatabaseHealth(BaseModel):
    status: Literal["ok", "error"]
    database: str | None = None
    role: str | None = None
    code: str | None = None

    @model_validator(mode="after")
    def success_has_identity(self) -> Self:
        if self.status == "ok" and (not self.database or not self.role):
            raise ValueError("Successful database health requires database and role identity")
        return self


class HealthReport(BaseModel):
    service: Literal["xhs-selection-platform"]
    version: str
    status: Literal["ok", "error"]
    api: Literal["ok"]
    database: DatabaseHealth
