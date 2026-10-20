from typing import Literal
from uuid import UUID

from pydantic import Field, model_serializer, model_validator

from xhs_platform.contracts.core import (
    Contract,
    Identity,
    Observation,
    Origin,
    Timestamp,
    canonical,
    digest,
)


class ObjectResult(Contract):
    result_key: Identity
    target_id: Identity
    outcome: Literal["success", "failed", "skip", "partial"]
    reason: Identity | None = None
    origin: Origin | None = None
    observed_at: Timestamp | None = None

    @model_serializer(mode="wrap")
    def serialize(self, handler):
        value = handler(self)
        if self.origin is None:
            value.pop("origin", None)
            value.pop("observed_at", None)
        return value

    @model_validator(mode="after")
    def attributed(self):
        if (self.origin is None) != (self.observed_at is None):
            raise ValueError("Result origin and time must be paired")
        return self


class Batch(Contract):
    contract_version: Literal["1.0"] = "1.0"
    producer_name: Identity
    producer_version: Identity
    agent_id: UUID
    task_id: UUID
    shard_id: UUID
    attempt_id: UUID
    lease_token: Identity
    idempotency_key: Identity
    checkpoint_revision: int = Field(ge=0)
    observations: list[Observation] = Field(default_factory=list, max_length=100)
    results: list[ObjectResult] = Field(default_factory=list, max_length=100)
    checkpoint: dict = Field(default_factory=dict)

    @model_validator(mode="after")
    def bounded(self):
        if (
            not 1 <= len(self.observations) + len(self.results) <= 100
            or len(canonical(self).encode()) > 1024 * 1024
        ):
            raise ValueError("Batch outside item or byte limits")
        if len({o.observation_key for o in self.observations}) != len(self.observations):
            raise ValueError("Duplicate observation in batch")
        if len({o.result_key for o in self.results}) != len(self.results):
            raise ValueError("Duplicate result in batch")
        return self

    def payload_digest(self):
        return digest(
            self.model_dump(mode="json", exclude={"agent_id", "attempt_id", "lease_token"})
        )
