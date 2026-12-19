"""Descoberta de ferramentas do Android SDK (sem variáveis globais)."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

from .config import Config


def find_sdk(cfg: Config) -> Path | None:
    home = Path.home()
    candidates: list[str | Path | None] = [
        cfg.android_home,
        os.environ.get("ANDROID_HOME"),
        os.environ.get("ANDROID_SDK_ROOT"),
        home / "Android" / "Sdk",
        home / "Android" / "sdk",
        home / "android-sdk",
        home / "Android" / "Sdk" / "latest",
        Path("/opt/android-sdk"),
        Path("/opt/android"),
    ]
    seen: set[str] = set()
    for cand in candidates:
        if not cand:
            continue
        path = Path(cand).expanduser()
        key = str(path)
        if key in seen or not path.is_dir():
            continue
        seen.add(key)
        if (path / "platform-tools").is_dir() or (path / "cmdline-tools").is_dir() or (path / "emulator").is_dir():
            return path
    return None


def _cmdline_tool(sdk: Path, name: str) -> Path | None:
    roots = [sdk / "cmdline-tools" / "latest" / "bin"]
    extra = sorted((sdk / "cmdline-tools").glob("*/bin"), reverse=True)
    for root in roots + extra:
        cand = root / name
        if cand.is_file():
            return cand
    return None


def sdkmanager(sdk: Path | None) -> Path | None:
    return _cmdline_tool(sdk, "sdkmanager") if sdk else None


def avdmanager(sdk: Path | None) -> Path | None:
    return _cmdline_tool(sdk, "avdmanager") if sdk else None


def emulator_bin(sdk: Path | None) -> Path | None:
    if not sdk:
        return None
    cand = sdk / "emulator" / "emulator"
    return cand if cand.is_file() else None


def adb_bin(sdk: Path | None) -> str | None:
    if sdk:
        cand = sdk / "platform-tools" / "adb"
        if cand.is_file():
            return str(cand)
    return shutil.which("adb")


def _version_key(name: str) -> tuple:
    parts = []
    for piece in name.replace("-", ".").split("."):
        parts.append((0, int(piece)) if piece.isdigit() else (1, piece))
    return tuple(parts)


def latest_build_tools(sdk: Path | None) -> Path | None:
    if not sdk:
        return None
    root = sdk / "build-tools"
    if not root.is_dir():
        return None
    dirs = [d for d in root.iterdir() if d.is_dir()]
    if not dirs:
        return None
    return max(dirs, key=lambda d: _version_key(d.name))


def aapt2_bin(sdk: Path | None) -> Path | None:
    bt = latest_build_tools(sdk)
    if not bt:
        return None
    cand = bt / "aapt2"
    return cand if cand.is_file() else None


def image_dir(sdk: Path, image_id: str) -> Path:
    """system-images;android-36;google_apis_playstore;x86_64 ->
    <sdk>/system-images/android-36/google_apis_playstore/x86_64
    """
    parts = image_id.split(";")
    if len(parts) != 4 or parts[0] != "system-images":
        raise ValueError(f"id de system image inválido: {image_id}")
    return sdk.joinpath("system-images", *parts[1:])


def image_installed(sdk: Path | None, image_id: str) -> bool:
    if not sdk:
        return False
    try:
        d = image_dir(sdk, image_id)
    except ValueError:
        return False
    return (d / "system.img").is_file() and (d / "system.img").stat().st_size > 0


def parse_image_id(image_id: str) -> dict[str, str]:
    parts = image_id.split(";")
    if len(parts) != 4 or parts[0] != "system-images":
        raise ValueError(f"id de system image inválido: {image_id!r} (esperado system-images;<api>;<variante>;<abi>)")
    return {
        "api": parts[1].replace("android-", ""),
        "variant": parts[2],
        "abi": parts[3],
    }


def avd_home() -> Path:
    return Path(os.environ.get("ANDROID_AVD_HOME") or Path.home() / ".android" / "avd").expanduser()


def avd_config_path(avd_name: str) -> Path:
    return avd_home() / f"{avd_name}.avd" / "config.ini"


def avd_exists(avd_name: str) -> bool:
    return avd_config_path(avd_name).is_file()


def list_avds() -> list[str]:
    home = avd_home()
    if not home.is_dir():
        return []
    names = []
    for ini in sorted(home.glob("*.ini")):
        if (home / f"{ini.stem}.avd").is_dir():
            names.append(ini.stem)
    return names
