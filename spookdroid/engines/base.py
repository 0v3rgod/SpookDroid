"""Interface comum dos motores de emulação (AVD/QEMU e futuros motores)."""

from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path
from typing import Callable, ClassVar, Sequence
from urllib.parse import quote

from ..adb import Adb
from ..config import Config, Paths
from ..errors import EngineError, SpookDroidError
from ..models import Device, EngineAvailability, EngineStatus

PLAY_STORE_PACKAGE = "com.android.vending"
StatusCallback = Callable[[str], None] | None


class Engine(ABC):
    id: ClassVar[str]
    label: ClassVar[str]
    description: ClassVar[str] = ""

    def __init__(self, cfg: Config, paths: Paths):
        self.cfg = cfg
        self.paths = paths

    # ------------------------------------------------------------ diagnóstico
    @abstractmethod
    def availability(self) -> EngineAvailability:
        """O motor está instalado/utilizável nesta máquina?"""

    # --------------------------------------------------------------- ciclo de vida
    @abstractmethod
    def status(self, device: Device) -> EngineStatus: ...

    @abstractmethod
    def start(
        self,
        device: Device,
        *,
        headless: bool = False,
        timeout: float = 600,
        on_status: StatusCallback = None,
    ) -> EngineStatus: ...

    @abstractmethod
    def stop(self, device: Device) -> str: ...

    @abstractmethod
    def adb(self, device: Device, *, wake: bool = True) -> Adb: ...

    # ------------------------------------------------------------------ ações
    def show_ui(self, device: Device) -> str:
        return "Este motor não tem uma janela separada para exibir."

    def launch(self, device: Device, package: str) -> str:
        return self.adb(device).start_app(package)

    def open_store(self, device: Device, query: str | None = None) -> str:
        adb = self.adb(device)
        if not adb.is_installed(PLAY_STORE_PACKAGE):
            raise EngineError(
                "Play Store (com.android.vending) não está instalado neste dispositivo. "
                "Crie um AVD com a imagem google_apis_playstore (padrão do SpookDroid) ou use "
                "'spookdroid get' (F-Droid) / 'spookdroid install' (APK)."
            )
        if query:
            encoded = quote(query, safe="")
            try:
                adb.start_intent("android.intent.action.VIEW", data=f"market://search?q={encoded}")
                return f"Play Store aberto com a busca por '{query}'"
            except SpookDroidError:
                # alguns builds ignoram market://; cai no lançamento normal da loja
                return self.launch(device, PLAY_STORE_PACKAGE) + f" (a busca por '{query}' não pôde ser aberta automaticamente)"
        return self.launch(device, PLAY_STORE_PACKAGE)

    def install(
        self,
        device: Device,
        apks: Sequence[Path],
        obbs: Sequence[tuple[str, Path]] = (),
        *,
        reinstall: bool = True,
        grant: bool = True,
    ) -> str:
        adb = self.adb(device)
        result = adb.install(apks, reinstall=reinstall, grant=grant)
        for pkg, obb in obbs:
            remote_dir = f"/sdcard/Android/obb/{pkg}"
            adb.shell(["mkdir", "-p", remote_dir], check=False)
            adb.push(obb, f"{remote_dir}/{obb.name}")
        return result
