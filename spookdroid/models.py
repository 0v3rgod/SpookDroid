"""Modelos de dados compartilhados entre CLI, motores e catálogo."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from .util import utcnow
from . import __version__


@dataclass
class Device:
    name: str
    engine: str
    profile: dict[str, Any] = field(default_factory=dict)
    created_at: str = field(default_factory=utcnow)
    auto: bool = False

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "Device":
        return cls(
            name=data["name"],
            engine=data["engine"],
            profile=data.get("profile") or {},
            created_at=data.get("created_at") or utcnow(),
            auto=bool(data.get("auto", False)),
        )


@dataclass
class EngineStatus:
    running: bool
    state: str  # running | frozen | booting | stopped | unavailable
    serial: str | None = None
    detail: str = ""
    android: str | None = None


@dataclass
class AppInfo:
    package: str
    label: str
    version: str = ""
    version_code: int = 0
    summary: str = ""
    download_url: str = ""
    filename: str = ""
    size: int = 0
    sha256: str = ""
    source: str = ""
    license: str = ""


@dataclass
class ApkInfo:
    package: str | None
    label: str
    version: str | None = None
    version_code: int | None = None
    min_sdk: str | None = None
    target_sdk: str | None = None
    path: Path | None = None
    is_split: bool = False
    split_name: str | None = None


@dataclass
class CheckResult:
    name: str
    status: str  # ok | warn | fail
    detail: str
    hint: str = ""


@dataclass
class EngineAvailability:
    available: bool
    summary: str
    detail: str = ""


class DeviceState:
    """Rótulos em pt-BR para os estados canônicos dos motores."""

    LABELS = {
        "running": "rodando",
        "frozen": "suspenso",
        "booting": "iniciando",
        "stopped": "parado",
        "unavailable": "indisponível",
    }

    @classmethod
    def label(cls, state: str) -> str:
        return cls.LABELS.get(state, state)


USER_AGENT = f"spookdroid/{__version__}"
