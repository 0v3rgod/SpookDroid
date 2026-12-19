"""Motor Waydroid: Android em container (rápido, usa o kernel do host).

O controle fino é feito por adb sobre a rede interna do Waydroid
(192.168.240.x:5555). Como o CLI roda sem root, usamos os serviços DBus do
Waydroid para acordar o container e autorizamos a chave adb do usuário
escrevendo em ~/.local/share/waydroid/data/misc/adb/adb_keys.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import time
from pathlib import Path

from ..adb import Adb
from ..config import Config, Paths
from ..errors import EngineError, SpookDroidError
from ..models import Device, EngineAvailability, EngineStatus
from ..sdk import adb_bin, find_sdk
from ..util import run
from .base import Engine, StatusCallback

WAYDROID_LIB = Path("/usr/lib/waydroid")
WAYDROID_CFG = Path("/var/lib/waydroid/waydroid.cfg")
WAYDROID_IMG = Path("/var/lib/waydroid/images/system.img")

_ipc_module = None
_ipc_tried = False


def _load_ipc():
    """Importa tools.helpers.ipc do Waydroid (precisa do módulo dbus)."""
    global _ipc_module, _ipc_tried
    if _ipc_tried:
        return _ipc_module
    _ipc_tried = True
    try:
        import dbus  # noqa: F401
    except Exception:
        return None
    if WAYDROID_LIB.is_dir() and str(WAYDROID_LIB) not in sys.path:
        sys.path.insert(0, str(WAYDROID_LIB))
    try:
        from tools.helpers import ipc  # type: ignore

        _ipc_module = ipc
    except Exception:
        _ipc_module = None
    return _ipc_module


def _session_bus_has_owner(name: str = "id.waydro.Session") -> bool | None:
    try:
        import dbus

        return bool(dbus.SessionBus().name_has_owner(name))
    except Exception:
        return None


class WaydroidEngine(Engine):
    id = "waydroid"
    label = "Waydroid (container Android)"
    description = "Android nativo em container (compartilha o kernel do host); imagem com GAPPS traz a Play Store."

    # ------------------------------------------------------------ utilidades
    def _waydroid(self) -> str | None:
        return shutil.which("waydroid")

    def _adb_path(self) -> str | None:
        return adb_bin(find_sdk(self.cfg))

    def _raw_status(self) -> tuple[str | None, str | None, str | None]:
        wd = self._waydroid()
        if not wd:
            return None, None, None
        try:
            cp = run([wd, "status"], timeout=15)
        except SpookDroidError:
            return None, None, None
        info: dict[str, str] = {}
        for line in (cp.stdout + "\n" + cp.stderr).splitlines():
            if ":" in line:
                key, value = line.split(":", 1)
                info[key.strip().lower()] = value.strip()
        session = info.get("session") or None
        container = info.get("container") or None
        ip = info.get("ip address") or None
        if session and session.upper() == "STOPPED":
            session = "STOPPED"
        return session, container, ip

    def _has_gapps(self) -> bool:
        try:
            return "gapps" in WAYDROID_CFG.read_text(errors="replace").lower()
        except OSError:
            return False

    def _session_info(self) -> dict | None:
        ipc = _load_ipc()
        if ipc is None:
            return None
        try:
            return dict(ipc.DBusContainerService().GetSession())
        except Exception:
            return None

    def _unfreeze(self) -> bool:
        ipc = _load_ipc()
        if ipc is None:
            return False
        try:
            cm = ipc.DBusContainerService()
            info = cm.GetSession()
            if str(info.get("state", "")).upper() == "FROZEN":
                cm.Unfreeze()
            return True
        except Exception:
            return False

    def _ensure_adb_key(self) -> bool:
        """Garante que a chave pública do adb do usuário está autorizada no Android."""
        info = self._session_info() or {}
        data_dir = Path(info.get("waydroid_data") or Path.home() / ".local/share/waydroid/data")
        if not data_dir.is_dir():
            return False
        key_pub = Path.home() / ".android" / "adbkey.pub"
        if not key_pub.exists():
            adb = self._adb_path() or "adb"
            try:
                run([adb, "start-server"], timeout=30)
            except SpookDroidError:
                return False
        try:
            key = key_pub.read_text().strip()
        except OSError:
            return False
        if not key:
            return False
        target = data_dir / "misc" / "adb" / "adb_keys"
        try:
            existing = target.read_text() if target.exists() else ""
            if key not in existing:
                target.parent.mkdir(parents=True, exist_ok=True)
                sep = "" if (not existing or existing.endswith("\n")) else "\n"
                target.write_text(existing + sep + key + "\n")
                target.chmod(0o640)
        except OSError:
            return False
        return True

    # ------------------------------------------------------------ diagnóstico
    def availability(self) -> EngineAvailability:
        wd = self._waydroid()
        if not wd or not WAYDROID_IMG.exists():
            return EngineAvailability(
                False,
                "não instalado",
                "instale o waydroid e rode 'waydroid init' (ou use o motor avd)",
            )
        session, container, _ip = self._raw_status()
        image = "imagem com GAPPS (Play Store)" if self._has_gapps() else "imagem AOSP (sem Play Store)"
        state = f"sessão {(session or 'parada').lower()}, container {(container or 'parado').lower()}"
        return EngineAvailability(True, "instalado", f"{image}; {state}")

    # ------------------------------------------------------------------- adb
    def adb(self, device: Device, *, wake: bool = True) -> Adb:
        session, container, ip = self._raw_status()
        if not session or session.upper() == "STOPPED":
            raise EngineError(
                f"a sessão do Waydroid não está rodando — inicie com: spookdroid start {device.name}"
            )
        if not ip:
            raise EngineError("não foi possível descobrir o IP do Waydroid (veja 'waydroid status')")
        serial = f"{ip}:5555"
        adb_path = self._adb_path()
        adm = Adb(serial, adb_path)
        if not wake:
            return adm
        # se o container está RUNNING e o adb conectado, já dá para usar
        if (container or "").upper() == "RUNNING" and adm.get_state() == "device":
            return adm

        # caso contrário, acorda o container via DBus (o adb pode continuar
        # "device" enquanto o container está congelado, então não basta olhar o adb)
        if not self._unfreeze():
            raise EngineError(
                "não foi possível acordar o Waydroid via DBus (módulo python 'dbus' indisponível?)"
            )
        self._ensure_adb_key()
        last = ""
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            _session, cont, _ip = self._raw_status()
            if (cont or "").upper() == "RUNNING":
                state = adm.get_state()
                if state == "device":
                    return adm
                if state in ("offline", "unauthorized"):
                    adm.disconnect(serial, timeout=8)
                last = adm.connect(serial, timeout=12)
                if "connected to" in last and "failed" not in last and adm.get_state() == "device":
                    return adm
            time.sleep(1.0)
        raise EngineError(
            f"não foi possível conectar ao adb do Waydroid ({serial}): {last.strip() or 'sem resposta'}. "
            "Confira 'waydroid status' e tente novamente."
        )

    # ---------------------------------------------------------- ciclo de vida
    def status(self, device: Device) -> EngineStatus:
        if not self._waydroid():
            return EngineStatus(False, "unavailable", None, "waydroid não instalado")
        session, container, ip = self._raw_status()
        if not session or session.upper() == "STOPPED":
            return EngineStatus(False, "stopped", None, "sessão Waydroid parada")
        serial = f"{ip}:5555" if ip and ip.upper() != "UNKNOWN" else None
        cont = (container or "").upper()
        state = "frozen" if cont == "FROZEN" else ("running" if cont == "RUNNING" else "booting")
        adb_state = None
        android = None
        if serial and state != "frozen":
            adb_state = Adb(serial, self._adb_path()).get_state(timeout=5)
            # nunca consultar o Android com o container congelado (os comandos travariam)
            if state == "running" and adb_state == "device":
                android = Adb(serial, self._adb_path()).android_version()
        detail = f"sessão {session.lower()}, container {(container or '?').lower()}"
        if state != "frozen":
            detail += f", adb {adb_state or 'desconectado'}"
        return EngineStatus(True, state, serial, detail, android)

    def _spawn_session(self) -> None:
        wd = self._waydroid()
        if not wd:
            raise EngineError("waydroid não instalado")
        log_path = self.paths.log_dir / "waydroid-session.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with open(log_path, "ab") as log:
            subprocess.Popen(
                [wd, "session", "start"],
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
                close_fds=True,
            )

    def start(
        self,
        device: Device,
        *,
        headless: bool = False,
        timeout: float = 180,
        on_status: StatusCallback = None,
    ) -> EngineStatus:
        tick = on_status or (lambda _m: None)
        if not self._waydroid() or not WAYDROID_IMG.exists():
            raise EngineError("Waydroid não está instalado. Instale o waydroid e rode 'waydroid init'.")
        session, _container, _ip = self._raw_status()
        if not session or session.upper() == "STOPPED":
            tick("Iniciando a sessão do Waydroid...")
            self._spawn_session()
            deadline = time.monotonic() + 90
            while time.monotonic() < deadline:
                time.sleep(2)
                session, _container, _ip = self._raw_status()
                if session and session.upper() == "RUNNING":
                    break
                if _session_bus_has_owner() is False:
                    break
            if not session or session.upper() != "RUNNING":
                log = self.paths.log_dir / "waydroid-session.log"
                raise EngineError(
                    "não foi possível iniciar a sessão do Waydroid. "
                    f"Veja o log em {log}. Se o serviço do container não estiver ativo, rode: "
                    "sudo systemctl start waydroid-container"
                )

        tick("Acordando o Android (Waydroid)...")
        adb = self.adb(device)  # desbloqueia via DBus, autoriza a chave e conecta o adb
        tick("Aguardando o Android ficar pronto...")
        adb.wait_ready(timeout=timeout, on_tick=lambda m: tick(m))
        return self.status(device)

    def stop(self, device: Device) -> str:
        session, _container, ip = self._raw_status()
        if not session or session.upper() == "STOPPED":
            return "Waydroid já está parado"
        wd = self._waydroid()
        try:
            cp = run([wd, "session", "stop"], timeout=45)
        except SpookDroidError as exc:
            raise EngineError(str(exc)) from exc
        if cp.returncode != 0:
            msg = (cp.stdout + cp.stderr).strip()
            raise EngineError(f"falha ao parar o Waydroid: {msg or 'erro desconhecido'}")
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            session, _container, _ip = self._raw_status()
            if not session or session.upper() == "STOPPED":
                break
            time.sleep(1)
        if ip:
            Adb(None, self._adb_path()).disconnect(f"{ip}:5555", timeout=8)
        return "Sessão Waydroid encerrada"

    # ----------------------------------------------------------------- ações
    def show_ui(self, device: Device) -> str:
        self.adb(device)  # garante que está acordado e conectado
        wd = self._waydroid()
        try:
            cp = run([wd, "show-full-ui"], timeout=30)
        except SpookDroidError as exc:
            raise EngineError(str(exc)) from exc
        if cp.returncode != 0:
            raise EngineError("falha ao exibir a UI do Waydroid: " + (cp.stdout + cp.stderr).strip())
        return "UI do Waydroid exibida (janela do Android)"

    def launch(self, device: Device, package: str) -> str:
        adb = self.adb(device)
        if not adb.is_installed(package):
            raise EngineError(f"app não instalado neste dispositivo: {package}")
        wd = self._waydroid()
        try:
            cp = run([wd, "app", "launch", package], timeout=30)
            if cp.returncode == 0 and "ERROR" not in (cp.stdout + cp.stderr):
                return f"'{package}' aberto no Waydroid"
        except SpookDroidError:
            pass
        return adb.start_app(package)

    def open_store(self, device: Device, query: str | None = None) -> str:
        from urllib.parse import quote

        from .base import PLAY_STORE_PACKAGE

        adb = self.adb(device)
        if not adb.is_installed(PLAY_STORE_PACKAGE):
            return super().open_store(device, query)  # levanta a mensagem de erro amigável
        # no Waydroid o monkey do adb não abre a Play Store de forma confiável;
        # usamos 'waydroid app launch' e, se houver busca, o intent market://
        msg = self.launch(device, PLAY_STORE_PACKAGE)
        if query:
            encoded = quote(query, safe="")
            try:
                time.sleep(1.5)
                adb.start_intent("android.intent.action.VIEW", data=f"market://search?q={encoded}")
                return f"Play Store aberto com a busca por '{query}'"
            except SpookDroidError:
                return msg + f" (a busca por '{query}' não pôde ser aberta automaticamente)"
        return msg
