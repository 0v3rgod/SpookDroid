"""Registro de motores disponíveis."""

from __future__ import annotations

from ..config import Config, Paths
from .avd import AvdEngine
from .base import PLAY_STORE_PACKAGE, Engine

ENGINES: dict[str, type[Engine]] = {
    AvdEngine.id: AvdEngine,
}


def build_engine(engine_id: str, cfg: Config, paths: Paths) -> Engine:
    try:
        cls = ENGINES[engine_id]
    except KeyError:
        raise ValueError(f"motor desconhecido: {engine_id} (disponíveis: {', '.join(ENGINES)})") from None
    return cls(cfg, paths)


__all__ = ["ENGINES", "PLAY_STORE_PACKAGE", "Engine", "AvdEngine", "build_engine"]
