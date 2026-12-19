"""Motor AVD: Android Emulator oficial (QEMU + KVM) do Android SDK.

Cada dispositivo vira um AVD chamado ``spookdroid_<nome>`` em ~/.android/avd.
O emulador roda como processo em segundo plano; o estado (pid, serial, porta,
log) fica em ~/.local/share/spookdroid/run/<nome>.json.
"""

from __future__ import annotations

import os
import re
import signal
import socket
import subprocess
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote

from ..adb import Adb
from ..config import Config, Paths
from ..errors import AdbError, DeviceError, EngineError, SpookDroidError
from ..models import Device, EngineAvailability, EngineStatus
from ..sdk import (
    adb_bin,
    avd_config_path,
    avd_exists,
    avd_home,
    avdmanager,
    emulator_bin,
    find_sdk,
    image_installed,
    parse_image_id,
    sdkmanager,
)
from ..util import pid_alive, pid_cmdline, read_json, run, tail, utcnow, write_json_atomic
from .base import Engine, StatusCallback

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,40}$")

# Overlays de emulação de aparelho (ex.: Pixel 7) que desenham o furo da câmera.
# Numa tela 1920x1080 paisagem o furo fica fora de posição (foi definido para a
# largura de retrato); desligar esses overlays deixa a tela sem a câmera.
CUTOUT_OVERLAY_PREFIXES = (
    "com.android.internal.emulation.",
    "com.android.systemui.emulation.",
)


def cutout_overlays(listing: str) -> list[str]:
    """Overlays de emulação ativos a partir da saída de ``cmd overlay list``."""
    active: list[str] = []
    for line in listing.splitlines():
        line = line.strip()
        if not line.startswith("[x]"):
            continue
        package = line[3:].strip()
        if package.startswith(CUTOUT_OVERLAY_PREFIXES):
            active.append(package)
    return active


def _patch_avd_config(cfg_path: Path, updates: dict[str, str]) -> None:
    lines = cfg_path.read_text().splitlines() if cfg_path.exists() else []
    remaining = dict(updates)
    out: list[str] = []
    for line in lines:
        if "=" in line and not line.lstrip().startswith("#"):
            key = line.split("=", 1)[0].strip()
            if key in remaining:
                out.append(f"{key}={remaining.pop(key)}")
                continue
        out.append(line)
    for key, value in remaining.items():
        out.append(f"{key}={value}")
    cfg_path.write_text("\n".join(out) + "\n")


class AvdEngine(Engine):
    id = "avd"
    label = "Android Emulator (QEMU/KVM)"
    description = "Emulador oficial do Android SDK; a imagem google_apis_playstore inclui a Play Store."

    # ------------------------------------------------------------ utilidades
    def _sdk(self) -> Path | None:
        return find_sdk(self.cfg)

    def _adb_path(self) -> str | None:
        return adb_bin(self._sdk())

    def _runtime_file(self, device: Device) -> Path:
        safe = re.sub(r"[^A-Za-z0-9_.-]", "_", device.name)
        return self.paths.run_dir / f"{safe}.json"

    def _read_runtime(self, device: Device) -> dict[str, Any] | None:
        return read_json(self._runtime_file(device))

    def _write_runtime(self, device: Device, data: dict[str, Any]) -> None:
        write_json_atomic(self._runtime_file(device), data)

    def _clear_runtime(self, device: Device) -> None:
        try:
            self._runtime_file(device).unlink()
        except FileNotFoundError:
            pass

    @staticmethod
    def _alive(rt: dict[str, Any]) -> bool:
        pid = rt.get("pid")
        if not pid or not pid_alive(int(pid)):
            return False
        cmd = pid_cmdline(int(pid)).lower()
        if not cmd:
            return True
        return "qemu" in cmd or "emulator" in cmd

    @staticmethod
    def _hide_cutout(adb: Adb) -> None:
        """Desliga os overlays de emulação que desenham o furo da câmera."""
        try:
            listing = adb.shell(["cmd", "overlay", "list"], check=False)
        except SpookDroidError:
            return
        overlays = cutout_overlays(listing)
        if overlays:
            adb.shell(["cmd", "overlay", "disable", *overlays], check=False)

    @staticmethod
    def _lock_orientation(adb: Adb) -> None:
        """Trava a rotação na orientação natural da tela do AVD.

        Sem isso o Android pode iniciar em retrato por causa dos sensores
        virtuais do emulador, deixando o conteúdo pequeno e centralizado na
        janela paisagem.
        """
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            try:
                adb.shell(["settings", "put", "system", "accelerometer_rotation", "0"], check=False)
                adb.shell(["settings", "put", "system", "user_rotation", "0"], check=False)
                value = adb.shell(
                    ["settings", "get", "system", "accelerometer_rotation"], check=False
                ).strip()
            except SpookDroidError:
                return
            if value == "0":
                return
            time.sleep(1)

    # ------------------------------------------------------------ diagnóstico
    def availability(self) -> EngineAvailability:
        sdk = self._sdk()
        sm = sdkmanager(sdk)
        if not sdk or not sm:
            return EngineAvailability(
                False,
                "Android SDK/cmdline-tools não encontrado",
                "instale o Android SDK (cmdline-tools) ou defina android_home na config / ANDROID_HOME",
            )
        emu = emulator_bin(sdk)
        adb = adb_bin(sdk)
        image = self.cfg.avd_image
        try:
            parts = parse_image_id(image)
            image_name = f"{parts['api']}/{parts['variant']}/{parts['abi']}"
        except ValueError:
            image_name = image
        detail = " | ".join(
            [
                f"SDK: {sdk}",
                f"emulador: {'ok' if emu else 'não instalado'}",
                f"adb: {'ok' if adb else 'ausente'}",
                f"imagem {image_name}: {'ok' if image_installed(sdk, image) else 'não instalada'}",
            ]
        )
        return EngineAvailability(True, "disponível", detail)

    # ---------------------------------------------------------------- criação
    def _sdkmanager_install(self, sdk: Path, sm: Path, packages: list[str]) -> None:
        log_path = self.paths.log_dir / "sdkmanager.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        env = os.environ.copy()
        env["ANDROID_HOME"] = str(sdk)
        env["ANDROID_SDK_ROOT"] = str(sdk)
        cp = run([str(sm), *packages], input="y\n" * 80, timeout=None, env=env)
        log_path.write_text(
            "$ sdkmanager " + " ".join(packages) + "\n\n" + cp.stdout + "\n" + cp.stderr, encoding="utf-8"
        )
        if cp.returncode != 0:
            raise EngineError(
                "sdkmanager falhou ao instalar: "
                + ", ".join(packages)
                + f"\nLog: {log_path}\n{tail(log_path, 700)}"
            )

    def create_device(
        self,
        name: str,
        *,
        image: str | None = None,
        hw_device: str | None = None,
        ram_mb: int | None = None,
        cores: int | None = None,
        gpu: str | None = None,
        data_size: str | None = None,
        install: bool = True,
        on_status: StatusCallback = None,
    ) -> Device:
        tick = on_status or (lambda _m: None)
        if not NAME_RE.fullmatch(name):
            raise DeviceError(
                "nome inválido: use letras minúsculas, números, '-' ou '_' (máx. 41 caracteres), ex.: pixel"
            )
        sdk = self._sdk()
        sm = sdkmanager(sdk)
        am = avdmanager(sdk)
        if not sdk or not sm or not am:
            raise EngineError(
                "Android SDK/cmdline-tools não encontrado. Instale o SDK ou defina android_home / ANDROID_HOME."
            )
        image = image or self.cfg.avd_image
        try:
            parts = parse_image_id(image)
        except ValueError as exc:
            raise DeviceError(str(exc)) from exc
        hw_device = hw_device or self.cfg.avd_device
        ram_mb = int(ram_mb or self.cfg.avd_ram_mb)
        cores = int(cores or self.cfg.avd_cores)
        gpu = gpu or self.cfg.avd_gpu
        data_size = data_size or self.cfg.avd_data_size
        screen_width = int(self.cfg.avd_screen_width)
        screen_height = int(self.cfg.avd_screen_height)
        screen_density = int(self.cfg.avd_screen_density)
        orientation = (self.cfg.avd_orientation or "landscape").strip().lower()
        if min(screen_width, screen_height, screen_density) <= 0:
            raise DeviceError(
                "avd_screen_width, avd_screen_height e avd_screen_density devem ser maiores que zero"
            )
        if orientation not in ("portrait", "landscape"):
            raise DeviceError("avd_orientation deve ser 'portrait' ou 'landscape'")
        avd_name = f"spookdroid_{name}"

        missing: list[str] = []
        if not emulator_bin(sdk):
            missing.append("emulator")
        if not (sdk / "platform-tools" / "adb").is_file():
            missing.append("platform-tools")
        if not image_installed(sdk, image):
            missing.append(image)
        if missing:
            if not install:
                raise EngineError(
                    "pacotes ausentes no SDK: " + ", ".join(missing) + " (rode sem --no-install para baixar)"
                )
            tick("Baixando pacotes do Android SDK (pode demorar; log em logs/sdkmanager.log)...")
            self._sdkmanager_install(sdk, sm, missing)

        env = os.environ.copy()
        env["ANDROID_HOME"] = str(sdk)
        env["ANDROID_SDK_ROOT"] = str(sdk)
        tick(f"Criando o AVD '{avd_name}' (perfil {hw_device})...")
        cp = run(
            [str(am), "create", "avd", "-n", avd_name, "-k", image, "-d", hw_device, "--force"],
            input="no\n",
            timeout=180,
            env=env,
        )
        if cp.returncode != 0 or not avd_exists(avd_name):
            msg = (cp.stdout + "\n" + cp.stderr).strip()
            raise EngineError("falha ao criar o AVD: " + (msg[-600:] or "saída vazia do avdmanager"))

        updates = {
            "hw.ramSize": str(ram_mb),
            "hw.cpu.ncore": str(cores),
            "hw.keyboard": "yes",
            "hw.gpu.enabled": "yes",
            "hw.gpu.mode": gpu,
            "showDeviceFrame": "no",
            "disk.dataPartition.size": data_size,
            "hw.lcd.width": str(screen_width),
            "hw.lcd.height": str(screen_height),
            "hw.lcd.density": str(screen_density),
            "hw.initialOrientation": orientation,
        }
        if "playstore" in parts["variant"]:
            updates["PlayStore.enabled"] = "true"
        _patch_avd_config(avd_config_path(avd_name), updates)

        profile = {
            "avd_name": avd_name,
            "image": image,
            "api": parts["api"],
            "variant": parts["variant"],
            "abi": parts["abi"],
            "device": hw_device,
            "ram_mb": ram_mb,
            "cores": cores,
            "gpu": gpu,
            "data_size": data_size,
            "screen_width": screen_width,
            "screen_height": screen_height,
            "screen_density": screen_density,
            "orientation": orientation,
        }
        return Device(name=name, engine=self.id, profile=profile)

    # --------------------------------------------------------------- portas
    @staticmethod
    def _ports_free(port: int) -> bool:
        for candidate in (port, port + 1):
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                try:
                    sock.bind(("127.0.0.1", candidate))
                except OSError:
                    return False
        return True

    def _pick_port(self, adb_path: str | None) -> int:
        try:
            used = {serial for serial, _state in Adb.list_devices(adb_path)}
        except SpookDroidError:
            used = set()
        for dev in self.paths.run_dir.glob("*.json") if self.paths.run_dir.is_dir() else []:
            try:
                rt = read_json(dev) or {}
                if rt.get("serial"):
                    used.add(rt["serial"])
            except Exception:
                pass
        for port in range(5554, 5690, 2):
            if f"emulator-{port}" in used:
                continue
            if self._ports_free(port):
                return port
        raise EngineError("nenhuma porta livre para o emulador (faixa 5554–5688)")

    # ---------------------------------------------------------- ciclo de vida
    def status(self, device: Device) -> EngineStatus:
        rt = self._read_runtime(device)
        if not rt:
            return EngineStatus(False, "stopped", None, "não iniciado")
        if not self._alive(rt):
            self._clear_runtime(device)
            return EngineStatus(False, "stopped", None, "não iniciado")
        adb = Adb(rt.get("serial"), self._adb_path())
        state = adb.get_state()
        detail = f"AVD {rt.get('avd')} · porta {rt.get('port')}" + (
            " · headless" if rt.get("headless") else " · janela"
        )
        if state != "device":
            return EngineStatus(True, "booting", rt.get("serial"), detail + f" · adb {state or 'conectando'}")
        if not adb.ready():
            return EngineStatus(True, "booting", rt.get("serial"), detail + " · finalizando boot")
        return EngineStatus(True, "running", rt.get("serial"), detail, adb.android_version())

    def start(
        self,
        device: Device,
        *,
        headless: bool = False,
        timeout: float = 600,
        on_status: StatusCallback = None,
    ) -> EngineStatus:
        tick = on_status or (lambda _m: None)
        sdk = self._sdk()
        emu = emulator_bin(sdk)
        adb_path = self._adb_path()
        if not sdk or not emu or not adb_path:
            raise EngineError(
                "Android Emulator não está instalado. Rode 'spookdroid create <nome>' para baixar SDK + imagem."
            )
        profile = device.profile
        avd_name = profile.get("avd_name") or f"spookdroid_{device.name}"
        if not avd_exists(avd_name):
            raise EngineError(
                f"o AVD '{avd_name}' não existe em {avd_home()}. Recrie o dispositivo com: spookdroid create {device.name}"
            )

        st = self.status(device)
        if st.state == "running":
            # garante a tela ajustada mesmo em AVDs antigos/já abertos
            adb = Adb(st.serial, adb_path)
            self._hide_cutout(adb)
            self._lock_orientation(adb)
            return st
        rt = self._read_runtime(device)
        if st.state == "booting" and rt:
            tick("O AVD já está iniciando; aguardando o boot terminar...")
            adb = Adb(rt.get("serial"), adb_path)
            adb.wait_ready(
                timeout=timeout,
                poll=2.0,
                on_tick=tick,
                abort_check=lambda: None
                if self._alive(rt)
                else "o processo do emulador encerrou durante o boot",
            )
            return self.status(device)

        port = self._pick_port(adb_path)
        serial = f"emulator-{port}"
        # IMPORTANTE: usa sempre o mesmo modo de GPU (headless ou com janela).
        # Trocar o renderer entre execuções faz o emulador descartar o snapshot e
        # recriar o userdata "from scratch" (perdendo apps instalados).
        gpu = profile.get("gpu") or self.cfg.avd_gpu or "auto"
        cmd = [
            str(emu),
            "-avd",
            avd_name,
            "-port",
            str(port),
            "-no-boot-anim",
            "-no-metrics",
            "-netdelay",
            "none",
            "-netspeed",
            "full",
            "-gpu",
            gpu,
        ]
        if headless:
            cmd.append("-no-window")
        env = os.environ.copy()
        env["ANDROID_HOME"] = str(sdk)
        env["ANDROID_SDK_ROOT"] = str(sdk)
        safe_name = re.sub(r"[^A-Za-z0-9_.-]", "_", device.name)
        log_path = self.paths.log_dir / f"avd-{safe_name}.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with open(log_path, "wb") as log:
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
                close_fds=True,
                env=env,
                cwd=str(sdk),
            )
        rt = {
            "pid": proc.pid,
            "serial": serial,
            "port": port,
            "avd": avd_name,
            "log": str(log_path),
            "headless": bool(headless),
            "gpu": gpu,
            "started_at": utcnow(),
        }
        self._write_runtime(device, rt)
        tick(f"Emulador iniciado (pid {proc.pid}, GPU {gpu}); aguardando o Android iniciar...")

        def abort_reason() -> str | None:
            rc = proc.poll()
            if rc is not None:
                return (
                    f"o emulador encerrou durante o boot (código {rc}). "
                    f"Log ({log_path}): {tail(log_path, 500)}"
                )
            return None

        adb = Adb(serial, adb_path)
        try:
            adb.wait_ready(timeout=timeout, poll=2.0, on_tick=tick, abort_check=abort_reason)
        except AdbError as exc:
            raise EngineError(f"{exc}\nLog do emulador: {log_path}\n{tail(log_path, 800)}") from exc
        # tira o furo da câmera do perfil do aparelho (fica deslocado em 1920x1080 paisagem)
        self._hide_cutout(adb)
        # trava em paisagem: o emulador pode iniciar em retrato pelos sensores virtuais
        self._lock_orientation(adb)
        # se o processo morreu logo depois do boot, deixa o status refletir isso
        return self.status(device)

    def stop(self, device: Device) -> str:
        rt = self._read_runtime(device)
        if not rt:
            return "AVD já está parado"
        if not self._alive(rt):
            self._clear_runtime(device)
            return "AVD já estava parado (estado limpo)"
        pid = int(rt["pid"])
        serial = rt.get("serial")
        try:
            Adb(serial, self._adb_path()).emu_kill(timeout=15)
        except SpookDroidError:
            pass
        deadline = time.monotonic() + 45
        while time.monotonic() < deadline and self._alive(rt):
            time.sleep(0.5)
        if self._alive(rt):
            try:
                os.kill(pid, signal.SIGTERM)
            except OSError:
                pass
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline and self._alive(rt):
                time.sleep(0.5)
        if self._alive(rt):
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
            time.sleep(0.3)
        self._clear_runtime(device)
        return f"AVD '{rt.get('avd')}' encerrado"

    def adb(self, device: Device, *, wake: bool = True) -> Adb:
        st = self.status(device)
        if st.serial and st.state in ("running", "booting"):
            return Adb(st.serial, self._adb_path())
        raise EngineError(
            f"o dispositivo '{device.name}' não está rodando — inicie com: spookdroid start {device.name}"
        )

    # ----------------------------------------------------------------- ações
    def show_ui(self, device: Device) -> str:
        rt = self._read_runtime(device)
        st = self.status(device)
        if not st.running:
            raise EngineError(f"o dispositivo '{device.name}' não está rodando")
        if rt and rt.get("headless"):
            raise EngineError(
                "o AVD está rodando em modo headless (sem janela). Pare e inicie sem --headless para ver a tela."
            )
        return f"a janela do emulador '{device.name}' está aberta no desktop"
