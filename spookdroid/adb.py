"""Cliente fino para o adb (Android Debug Bridge)."""

from __future__ import annotations

import shlex
import shutil
import subprocess
import time
from pathlib import Path
from typing import Callable, Sequence

from .errors import AdbError, EngineError, InstallError


def _combine(cp: subprocess.CompletedProcess) -> str:
    parts = []
    if cp.stdout:
        parts.append(cp.stdout if isinstance(cp.stdout, str) else cp.stdout.decode("utf-8", "replace"))
    if cp.stderr:
        parts.append(cp.stderr if isinstance(cp.stderr, str) else cp.stderr.decode("utf-8", "replace"))
    return "\n".join(p.strip() for p in parts if p and p.strip()).strip()


def _clean_install_error(out: str) -> str:
    lines = [ln.strip() for ln in out.splitlines() if ln.strip()]
    for ln in lines:
        if "Failure [" in ln or ln.startswith("Failure") or "Error:" in ln or "failed to install" in ln.lower():
            return ln
    return lines[-1] if lines else "falha desconhecida no adb"


class Adb:
    """Wraps do executável adb, opcionalmente preso a um dispositivo (-s serial)."""

    def __init__(self, serial: str | None = None, adb_path: str | Path | None = None):
        self.serial = serial
        self.adb = str(adb_path) if adb_path else (shutil.which("adb") or "adb")

    # ------------------------------------------------------------------ base
    def _cmd(self, *args: str) -> list[str]:
        cmd = [self.adb]
        if self.serial:
            cmd += ["-s", self.serial]
        cmd += [str(a) for a in args]
        return cmd

    def run(self, *args: str, timeout: float | None = 60, binary: bool = False) -> subprocess.CompletedProcess:
        try:
            return subprocess.run(
                self._cmd(*args),
                capture_output=True,
                text=not binary,
                errors=None if binary else "replace",
                timeout=timeout,
            )
        except FileNotFoundError as exc:
            raise AdbError(f"adb não encontrado ({self.adb}). Instale o pacote platform-tools.") from exc
        except subprocess.TimeoutExpired as exc:
            raise AdbError(f"adb {' '.join(args[:2])}: tempo esgotado após {timeout}s") from exc

    def output(self, *args: str, timeout: float | None = 60) -> str:
        cp = self.run(*args, timeout=timeout)
        if cp.returncode != 0:
            msg = _combine(cp) or f"código de saída {cp.returncode}"
            raise AdbError(f"adb {' '.join(args[:2])}: {msg}")
        return cp.stdout

    # --------------------------------------------------------------- conexão
    @staticmethod
    def list_devices(adb_path: str | Path | None = None) -> list[tuple[str, str]]:
        adb = Adb(None, adb_path)
        cp = adb.run("devices", timeout=15)
        if cp.returncode != 0:
            raise AdbError(_combine(cp) or "falha ao listar dispositivos adb")
        devices: list[tuple[str, str]] = []
        for line in cp.stdout.splitlines()[1:]:
            line = line.strip()
            if not line or line.startswith("*"):
                continue
            fields = line.split()
            if len(fields) >= 2:
                devices.append((fields[0], fields[1]))
        return devices

    def connect(self, addr: str, timeout: float = 15) -> str:
        cp = self.run("connect", addr, timeout=timeout)
        return _combine(cp)

    def disconnect(self, addr: str | None = None, timeout: float = 10) -> str:
        args = ["disconnect"] + ([addr] if addr else [])
        cp = self.run(*args, timeout=timeout)
        return _combine(cp)

    def get_state(self, timeout: float = 8) -> str | None:
        """Retorna 'device', 'offline', 'unauthorized' ou None (desconectado)."""
        try:
            cp = self.run("get-state", timeout=timeout)
        except AdbError:
            return None
        if cp.returncode == 0 and cp.stdout.strip() == "device":
            return "device"
        text = _combine(cp).lower()
        if "offline" in text:
            return "offline"
        if "unauthorized" in text:
            return "unauthorized"
        return None

    # ----------------------------------------------------------------- shell
    def shell_cp(self, cmd: str | Sequence[str], timeout: float | None = 60) -> subprocess.CompletedProcess:
        if isinstance(cmd, str):
            args = ["shell", cmd]
        else:
            args = ["shell", *[str(c) for c in cmd]]
        return self.run(*args, timeout=timeout)

    def shell(self, cmd: str | Sequence[str], timeout: float | None = 60, check: bool = True) -> str:
        cp = self.shell_cp(cmd, timeout=timeout)
        if check and cp.returncode != 0:
            msg = _combine(cp) or f"código de saída {cp.returncode}"
            raise AdbError(f"shell '{cmd if isinstance(cmd, str) else ' '.join(cmd)}': {msg}")
        return cp.stdout

    def getprop(self, name: str, timeout: float = 10) -> str:
        return self.shell(["getprop", name], timeout=timeout).strip()

    def android_version(self) -> str | None:
        try:
            value = self.getprop("ro.build.version.release")
            return value or None
        except AdbError:
            return None

    def sdk_int(self) -> str | None:
        try:
            return self.getprop("ro.build.version.sdk") or None
        except AdbError:
            return None

    # ------------------------------------------------------------------ boot
    def boot_completed(self) -> bool:
        try:
            cp = self.shell_cp(["getprop", "sys.boot_completed"], timeout=10)
        except AdbError:
            return False
        return cp.returncode == 0 and cp.stdout.strip() == "1"

    def ready(self) -> bool:
        if not self.boot_completed():
            return False
        try:
            cp = self.shell_cp(["pm", "path", "android"], timeout=15)
        except AdbError:
            return False
        return cp.returncode == 0 and cp.stdout.strip().startswith("package:")

    def wait_ready(
        self,
        timeout: float = 600,
        poll: float = 2.0,
        on_tick: Callable[[str], None] | None = None,
        abort_check: Callable[[], str | None] | None = None,
    ) -> None:
        started = time.monotonic()
        deadline = started + timeout
        last = ""
        while True:
            if abort_check:
                msg = abort_check()
                if msg:
                    raise AdbError(msg)
            if self.ready():
                return
            elapsed = time.monotonic() - started
            if time.monotonic() >= deadline:
                raise AdbError(
                    f"tempo esgotado ({timeout:.0f}s) aguardando o Android ficar pronto"
                    + (f" — último erro: {last}" if last else "")
                )
            if on_tick:
                on_tick(f"Aguardando o Android iniciar... ({elapsed:.0f}s)")
            time.sleep(poll)

    # ------------------------------------------------------------- aplicativos
    def list_packages(self, third_party_only: bool = False, timeout: float = 60) -> list[str]:
        args = ["pm", "list", "packages"] + (["-3"] if third_party_only else [])
        out = self.shell(args, timeout=timeout, check=False)
        pkgs = []
        for line in out.splitlines():
            line = line.strip()
            if line.startswith("package:"):
                pkgs.append(line.split(":", 1)[1].strip())
        return sorted(set(pkgs))

    def is_installed(self, package: str) -> bool:
        try:
            out = self.shell(["pm", "path", package], timeout=20, check=False)
        except AdbError:
            return False
        return out.strip().startswith("package:")

    def install(
        self,
        apks: Sequence[Path | str],
        reinstall: bool = True,
        grant: bool = True,
        timeout: float = 900,
    ) -> str:
        apk_list = [str(p) for p in apks]
        if not apk_list:
            raise InstallError("nenhum APK para instalar")
        cmd = ["install-multiple" if len(apk_list) > 1 else "install"]
        if reinstall:
            cmd.append("-r")
        if grant:
            cmd.append("-g")
        cmd += apk_list
        cp = self.run(*cmd, timeout=timeout)
        out = _combine(cp)
        if cp.returncode == 0 and "Success" in out:
            return "Success"
        raise InstallError(_clean_install_error(out))

    def uninstall(self, package: str, timeout: float = 90) -> str:
        cp = self.run("uninstall", package, timeout=timeout)
        out = _combine(cp)
        if "Success" in out:
            return "Success"
        raise InstallError(f"não foi possível desinstalar {package}: {_clean_install_error(out)}")

    def start_app(self, package: str) -> str:
        if not self.is_installed(package):
            raise EngineError(f"app não instalado neste dispositivo: {package}")
        cp = self.shell_cp(
            ["monkey", "-p", package, "-c", "android.intent.category.LAUNCHER", "1"], timeout=45
        )
        out = _combine(cp)
        if "No activities found" in out or "monkey aborted" in out:
            raise EngineError(
                f"o app {package} não tem uma activity de launcher (não dá para abrir pela tela inicial)"
            )
        if "Events injected: 1" not in out:
            raise EngineError(f"não foi possível abrir {package}: {out[-250:]}")
        return f"'{package}' aberto no Android"

    def start_intent(self, action: str, data: str | None = None, timeout: float = 30) -> str:
        args = ["am", "start", "-a", action]
        if data:
            args += ["-d", shlex.quote(data)]
        cp = self.shell_cp(args, timeout=timeout)
        out = _combine(cp)
        if cp.returncode != 0 or "Error:" in out or "Exception" in out or "Error type" in out:
            raise EngineError(f"não foi possível enviar o intent {action}: {out[-300:]}")
        return out.splitlines()[-1] if out else "intent enviado"

    def force_stop(self, package: str) -> str:
        self.shell(["am", "force-stop", package], timeout=30)
        return f"'{package}' encerrado"

    # -------------------------------------------------------------- arquivos/io
    def screencap(self, dest: Path, timeout: float = 45) -> Path:
        cp = self.run("exec-out", "screencap", "-p", timeout=timeout, binary=True)
        data = cp.stdout or b""
        if cp.returncode != 0 or not data.startswith(b"\x89PNG"):
            err = (cp.stderr or b"").decode("utf-8", "replace").strip()
            raise AdbError(f"falha ao capturar a tela: {err or 'saída inesperada do screencap'}")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        return dest

    def push(self, local: Path | str, remote: str, timeout: float = 300) -> str:
        cp = self.run("push", str(local), remote, timeout=timeout)
        if cp.returncode != 0:
            raise AdbError(_combine(cp) or "falha no adb push")
        return _combine(cp)

    def pull(self, remote: str, local: Path | str, timeout: float = 300) -> str:
        cp = self.run("pull", remote, str(local), timeout=timeout)
        if cp.returncode != 0:
            raise AdbError(_combine(cp) or "falha no adb pull")
        return _combine(cp)

    def emu_kill(self, timeout: float = 15) -> str:
        cp = self.run("emu", "kill", timeout=timeout)
        return _combine(cp)
