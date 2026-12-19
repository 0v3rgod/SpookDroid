"""Testes do wrapper adb (com executável falso) e de helpers da CLI."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from spookdroid.adb import Adb, _clean_install_error
from spookdroid.cli import _resolve_package
from spookdroid.config import Paths
from spookdroid.errors import AdbError, DeviceError, EngineError, InstallError
from spookdroid.models import Device
from spookdroid.registry import Registry

FAKE_ADB = """#!/bin/sh
# log de invocação (inclui -s serial quando houver)
printf '%s\\n' "$*" >> "$FAKE_ADB_LOG"
case "$1" in
  -s)
    shift 2
    ;;
esac
case "$1" in
  get-state)
    [ -n "$FAKE_ADB_STATE" ] || { echo "error: no devices/emulators found" >&2; exit 1; }
    echo "$FAKE_ADB_STATE"
    ;;
  devices)
    printf 'List of devices attached\\nemulator-5554\\tdevice\\n192.168.240.2:5555\\toffline\\n'
    ;;
  connect)
    echo "connected to $2"
    ;;
  install|install-multiple)
    case "$*" in
      *ruim.apk*) echo "Performing Streamed Install"; echo "Failure [INSTALL_FAILED_INVALID_APK]"; exit 1 ;;
      *) echo "Performing Streamed Install"; echo "Success" ;;
    esac
    ;;
  uninstall)
    if [ "$2" = "com.protegido" ]; then
      echo "Failure [DELETE_FAILED_INTERNAL_ERROR]"
      exit 1
    fi
    echo "Success"
    ;;
  shell)
    shift
    if [ "$1" = "monkey" ]; then
      echo "Events injected: 1"
      exit 0
    fi
    if [ "$1" = "am" ] && [ "$2" = "start" ]; then
      echo "Starting: Intent"
      echo "Error: Activity not started"
      exit 0
    fi
    echo "shell-ok"
    ;;
  *)
    echo "ok"
    ;;
esac
"""


class FakeAdbTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.adb_path = self.root / "adb"
        self.adb_path.write_text(FAKE_ADB, encoding="utf-8")
        self.adb_path.chmod(0o755)
        self.log = self.root / "log.txt"
        import os

        os.environ["FAKE_ADB_LOG"] = str(self.log)
        os.environ.pop("FAKE_ADB_STATE", None)

    def tearDown(self) -> None:
        import os

        os.environ.pop("FAKE_ADB_LOG", None)
        os.environ.pop("FAKE_ADB_STATE", None)
        self._tmp.cleanup()

    def _calls(self) -> list[str]:
        return self.log.read_text(encoding="utf-8").splitlines() if self.log.exists() else []

    def test_install_apk_unico_e_multiplo(self) -> None:
        adb = Adb(None, self.adb_path)
        self.assertEqual(adb.install([self.root / "app.apk"]), "Success")
        self.assertEqual(adb.install([self.root / "a.apk", self.root / "b.apk"]), "Success")
        self.assertEqual(adb.install([self.root / "c.apk"], reinstall=False, grant=False), "Success")
        calls = self._calls()
        self.assertEqual(calls[0], f"install -r -g {self.root / 'app.apk'}")
        self.assertEqual(calls[1], f"install-multiple -r -g {self.root / 'a.apk'} {self.root / 'b.apk'}")
        self.assertEqual(calls[2], f"install {self.root / 'c.apk'}")

    def test_install_falha(self) -> None:
        adb = Adb(None, self.adb_path)
        with self.assertRaises(InstallError) as ctx:
            adb.install([self.root / "ruim.apk"])
        self.assertIn("INSTALL_FAILED_INVALID_APK", str(ctx.exception))
        with self.assertRaises(InstallError):
            adb.install([])

    def test_serial_e_uninstall(self) -> None:
        adb = Adb("emulator-5554", self.adb_path)
        self.assertEqual(adb.uninstall("com.ok"), "Success")
        self.assertIn("-s emulator-5554 uninstall com.ok", self._calls()[-1])
        with self.assertRaises(InstallError) as ctx:
            adb.uninstall("com.protegido")
        self.assertIn("DELETE_FAILED_INTERNAL_ERROR", str(ctx.exception))

    def test_get_state(self) -> None:
        import os

        adb = Adb("serial", self.adb_path)
        self.assertIsNone(adb.get_state())
        os.environ["FAKE_ADB_STATE"] = "device"
        self.assertEqual(adb.get_state(), "device")
        os.environ["FAKE_ADB_STATE"] = "offline"
        self.assertEqual(adb.get_state(), "offline")

    def test_list_devices(self) -> None:
        devices = Adb.list_devices(self.adb_path)
        self.assertEqual(devices, [("emulator-5554", "device"), ("192.168.240.2:5555", "offline")])

    def test_start_app_e_intent(self) -> None:
        adb = Adb(None, self.adb_path)
        # is_installed -> shell pm path ... (script devolve "shell-ok" -> False)
        with self.assertRaises(EngineError):
            adb.start_app("com.exemplo")
        # start_intent: am start devolve "Error:" -> EngineError
        with self.assertRaises(EngineError) as ctx:
            adb.start_intent("android.intent.action.VIEW", data="market://search?q=a b")
        self.assertIn("não foi possível enviar o intent", str(ctx.exception))
        call = self._calls()[-1]
        self.assertIn("am start -a android.intent.action.VIEW -d 'market://search?q=a b'", call)

    def test_timeout_e_inexistente(self) -> None:
        adb = Adb(None, self.root / "nao-existe")
        with self.assertRaises(AdbError):
            adb.run("devices")

    def test_clean_install_error(self) -> None:
        out = "Performing Streamed Install\nFailure [INSTALL_FAILED_VERSION_DOWNGRADE]\n"
        self.assertEqual(_clean_install_error(out), "Failure [INSTALL_FAILED_VERSION_DOWNGRADE]")
        self.assertEqual(_clean_install_error("linha 1\nlinha 2"), "linha 2")
        self.assertEqual(_clean_install_error(""), "falha desconhecida no adb")


class StubAdb:
    def __init__(self, all_pkgs: list[str], third: list[str]):
        self._all = all_pkgs
        self._third = third

    def list_packages(self, third_party_only: bool = False) -> list[str]:
        return list(self._third if third_party_only else self._all)


class ResolvePackageTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.paths = Paths(Path(self._tmp.name) / "data", Path(self._tmp.name) / "config.toml")
        self.reg = Registry(self.paths)
        self.reg.meta = {
            "org.fdroid.fdroid": {"label": "F-Droid"},
            "com.example.notes": {"label": "Notes"},
            "com.example.notepad": {"label": "Notepad"},
        }
        self.adb = StubAdb(
            ["android", "com.android.settings", "org.fdroid.fdroid", "com.example.notes", "com.example.notepad"],
            ["org.fdroid.fdroid", "com.example.notes", "com.example.notepad"],
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_pacote_exato(self) -> None:
        self.assertEqual(_resolve_package("com.android.settings", self.adb, self.reg), "com.android.settings")

    def test_por_parte_do_pacote_ou_rotulo(self) -> None:
        self.assertEqual(_resolve_package("fdroid", self.adb, self.reg), "org.fdroid.fdroid")
        self.assertEqual(_resolve_package("F-Droid", self.adb, self.reg), "org.fdroid.fdroid")
        self.assertEqual(_resolve_package("notes", self.adb, self.reg), "com.example.notes")

    def test_ambiguo(self) -> None:
        with self.assertRaises(DeviceError) as ctx:
            _resolve_package("note", self.adb, self.reg)
        msg = str(ctx.exception)
        self.assertIn("mais de um app", msg)
        self.assertIn("com.example.notepad", msg)
        self.assertIn("com.example.notes", msg)

    def test_nao_encontrado(self) -> None:
        with self.assertRaises(DeviceError) as ctx:
            _resolve_package("inexistente", self.adb, self.reg)
        self.assertIn("nenhum app instalado", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
