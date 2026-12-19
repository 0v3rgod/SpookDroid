"""Checagens de ambiente do comando `spookdroid doctor`."""

from __future__ import annotations

import os
from pathlib import Path

from .config import Config, Paths
from .engines.waydroid import WaydroidEngine
from .errors import SpookDroidError
from .models import CheckResult
from .sdk import (
    adb_bin,
    emulator_bin,
    find_sdk,
    image_installed,
    parse_image_id,
    sdkmanager,
)
from .util import free_gb, run


def collect_checks(cfg: Config, paths: Paths) -> list[CheckResult]:
    checks: list[CheckResult] = []

    # 1. virtualização
    kvm = Path("/dev/kvm")
    if kvm.exists() and os.access(kvm, os.R_OK | os.W_OK):
        checks.append(CheckResult("Virtualização (KVM)", "ok", "/dev/kvm disponível — aceleração por hardware ativa"))
    else:
        checks.append(
            CheckResult(
                "Virtualização (KVM)",
                "fail",
                "/dev/kvm ausente ou sem permissão de leitura/escrita",
                "ative VT-x/AMD-V na BIOS e garanta acesso ao /dev/kvm (ex.: grupo kvm)",
            )
        )

    # 2. sessão gráfica
    wayland = os.environ.get("WAYLAND_DISPLAY")
    display = os.environ.get("DISPLAY")
    if wayland or display:
        detail = f"WAYLAND_DISPLAY={wayland}" if wayland else f"DISPLAY={display}"
        checks.append(CheckResult("Sessão gráfica", "ok", detail))
    else:
        checks.append(
            CheckResult(
                "Sessão gráfica",
                "warn",
                "sem WAYLAND_DISPLAY/DISPLAY",
                "o AVD só abre janela com sessão gráfica; use 'spookdroid start <dev> --headless' para automação",
            )
        )

    sdk = find_sdk(cfg)

    # 3. adb
    adb = adb_bin(sdk)
    if adb:
        detail = adb
        try:
            cp = run([adb, "version"], timeout=10)
            first = cp.stdout.splitlines()[0].strip() if cp.stdout else ""
            if first:
                detail = f"{first} ({adb})"
        except SpookDroidError:
            pass
        checks.append(CheckResult("ADB", "ok", detail))
    else:
        checks.append(
            CheckResult(
                "ADB",
                "fail",
                "adb não encontrado",
                "instale platform-tools (sdkmanager 'platform-tools') ou o pacote android-tools",
            )
        )

    # 4. Android SDK
    if sdk and sdkmanager(sdk):
        checks.append(CheckResult("Android SDK", "ok", f"{sdk} (cmdline-tools ok)"))
    else:
        checks.append(
            CheckResult(
                "Android SDK",
                "fail",
                "SDK/cmdline-tools não encontrado",
                "instale o Android SDK ou defina android_home na config / ANDROID_HOME",
            )
        )

    # 5. emulador
    emu = emulator_bin(sdk)
    if emu:
        try:
            cp = run([str(emu), "-version"], timeout=20)
            version = cp.stdout.splitlines()[0].strip() if cp.stdout else str(emu)
        except SpookDroidError:
            version = str(emu)
        checks.append(CheckResult("Android Emulator (QEMU)", "ok", version))
    else:
        checks.append(
            CheckResult(
                "Android Emulator (QEMU)",
                "warn",
                "não instalado",
                "será baixado automaticamente no primeiro 'spookdroid create'",
            )
        )

    # 6. imagem com Play Store
    image = cfg.avd_image
    if image_installed(sdk, image):
        try:
            parts = parse_image_id(image)
            nice = f"Android {parts['api']} · {parts['variant']} · {parts['abi']}"
        except ValueError:
            nice = image
        checks.append(CheckResult("Imagem Play Store", "ok", f"{nice} instalada"))
    else:
        checks.append(
            CheckResult(
                "Imagem Play Store",
                "warn",
                f"{image} não instalada",
                "será baixada automaticamente no primeiro 'spookdroid create' (~2,3 GB)",
            )
        )

    # 7. waydroid
    wd = WaydroidEngine(cfg, paths)
    avail = wd.availability()
    if avail.available:
        checks.append(CheckResult("Waydroid", "ok", avail.detail))
    else:
        checks.append(
            CheckResult(
                "Waydroid",
                "warn",
                avail.detail,
                "opcional: o Waydroid roda Android em container (leve); sem ele o motor avd continua funcionando",
            )
        )

    # 8. disco
    free = free_gb(Path.home())
    status = "ok" if free >= 20 else ("warn" if free >= 8 else "fail")
    checks.append(
        CheckResult(
            "Espaço em disco",
            status,
            f"{free:.1f} GB livres em {Path.home()}",
            "" if status == "ok" else "cada AVD usa de 4 a 8 GB; libere espaço",
        )
    )

    # 9. catálogo F-Droid
    if paths.index_file.exists():
        mb = paths.index_file.stat().st_size / (1024 * 1024)
        checks.append(CheckResult("Catálogo F-Droid", "ok", f"índice em cache ({mb:.0f} MB)"))
    else:
        checks.append(
            CheckResult(
                "Catálogo F-Droid",
                "ok",
                "índice ainda não baixado (será baixado no primeiro 'search'/'get', ~25 MB)",
            )
        )
    return checks
