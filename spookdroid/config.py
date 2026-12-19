"""Configuração e caminhos do SpookDroid.

- Config: ~/.config/spookdroid/config.toml (ou $SPOOKDROID_CONFIG)
- Dados: ~/.local/share/spookdroid (ou $SPOOKDROID_HOME)
"""

from __future__ import annotations

import json
import os
import tomllib
from dataclasses import dataclass, fields
from pathlib import Path
from typing import get_type_hints

from .util import write_text_atomic

DEFAULT_IMAGE = "system-images;android-36;google_apis_playstore;x86_64"


@dataclass
class Config:
    # dispositivo usado quando nenhum é passado em --device
    default_device: str | None = None
    default_engine: str = "avd"

    # Android SDK (None = detectar automaticamente)
    android_home: str | None = None

    # padrões para novos AVDs
    avd_image: str = DEFAULT_IMAGE
    avd_device: str = "pixel_7"
    avd_ram_mb: int = 4096
    avd_cores: int = 4
    avd_gpu: str = "auto"
    avd_data_size: str = "8G"
    # tela do Android: 1920x1080 paisagem preenche a tela de notebooks 1080p
    avd_screen_width: int = 1920
    avd_screen_height: int = 1080
    avd_screen_density: int = 240
    avd_orientation: str = "landscape"

    # catálogo F-Droid
    fdroid_index_url: str = "https://f-droid.org/repo/index-v2.json"
    fdroid_repo_url: str = "https://f-droid.org/repo"
    cache_ttl_hours: int = 24


@dataclass
class Paths:
    data_dir: Path
    config_file: Path

    @property
    def devices_file(self) -> Path:
        return self.data_dir / "devices.json"

    @property
    def apk_cache(self) -> Path:
        return self.data_dir / "apks"

    @property
    def cache_dir(self) -> Path:
        return self.data_dir / "cache"

    @property
    def tmp_dir(self) -> Path:
        return self.data_dir / "tmp"

    @property
    def run_dir(self) -> Path:
        return self.data_dir / "run"

    @property
    def log_dir(self) -> Path:
        return self.data_dir / "logs"

    @property
    def index_file(self) -> Path:
        return self.cache_dir / "fdroid-index-v2.json"


def resolve_paths() -> Paths:
    home = Path.home()
    data = Path(os.environ.get("SPOOKDROID_HOME") or home / ".local" / "share" / "spookdroid").expanduser()
    config_file = Path(
        os.environ.get("SPOOKDROID_CONFIG") or home / ".config" / "spookdroid" / "config.toml"
    ).expanduser()
    return Paths(data_dir=data, config_file=config_file)


def load_config(paths: Paths | None = None) -> Config:
    paths = paths or resolve_paths()
    cfg = Config()
    if not paths.config_file.exists():
        return cfg
    try:
        with open(paths.config_file, "rb") as fh:
            data = tomllib.load(fh)
    except (tomllib.TOMLDecodeError, OSError) as exc:
        raise SystemExit(f"erro ao ler {paths.config_file}: {exc}") from exc
    core = data.get("core", data)
    hints = get_type_hints(Config)
    for key, value in core.items():
        if not hasattr(cfg, key):
            continue
        typ = hints[key]
        if value is None or (typ is str or "None" in str(typ)) and value == "":
            setattr(cfg, key, None)
        elif isinstance(value, bool):
            setattr(cfg, key, value)
        elif isinstance(value, int):
            setattr(cfg, key, value)
        elif isinstance(value, str):
            setattr(cfg, key, value)
    return cfg


def save_config(cfg: Config, paths: Paths | None = None) -> None:
    paths = paths or resolve_paths()
    lines = [
        "# Configuração do SpookDroid",
        "# (edite à mão ou use: spookdroid config set <chave> <valor>)",
        "",
        "[core]",
    ]
    for f in fields(Config):
        value = getattr(cfg, f.name)
        if value is None:
            continue
        if isinstance(value, bool):
            rendered = "true" if value else "false"
        elif isinstance(value, int):
            rendered = str(value)
        else:
            rendered = json.dumps(str(value), ensure_ascii=False)
        lines.append(f"{f.name} = {rendered}")
    write_text_atomic(paths.config_file, "\n".join(lines) + "\n")


def set_config_value(cfg: Config, key: str, raw_value: str, paths: Paths | None = None) -> None:
    hints = get_type_hints(Config)
    if key not in hints:
        raise KeyError(key)
    typ = hints[key]
    if raw_value.lower() in ("none", "null", "") and (typ is str or "None" in str(typ)):
        setattr(cfg, key, None)
    elif typ is bool:
        setattr(cfg, key, raw_value.lower() in ("1", "true", "yes", "on", "sim"))
    elif typ is int:
        setattr(cfg, key, int(raw_value))
    else:
        setattr(cfg, key, raw_value)
    save_config(cfg, paths)


def config_as_dict(cfg: Config) -> dict:
    return {f.name: getattr(cfg, f.name) for f in fields(Config)}
