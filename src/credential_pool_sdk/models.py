from __future__ import annotations

from dataclasses import dataclass, field
from time import time
from typing import Any


@dataclass(slots=True)
class CredentialItem:
    key: str
    value: str
    kind: str
    status: str = "active"
    created_at: int = field(default_factory=lambda: int(time()))
    updated_at: int = field(default_factory=lambda: int(time()))
    meta: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "value": self.value,
            "kind": self.kind,
            "status": self.status,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "meta": self.meta,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "CredentialItem":
        return cls(
            key=str(data["key"]),
            value=str(data["value"]),
            kind=str(data["kind"]),
            status=str(data.get("status", "active")),
            created_at=int(data.get("created_at") or int(time())),
            updated_at=int(data.get("updated_at") or int(time())),
            meta=dict(data.get("meta") or {}),
        )


@dataclass(slots=True)
class PoolStats:
    total: int
    available: int
    leased: int
    failures: int
