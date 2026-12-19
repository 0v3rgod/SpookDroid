"""Testes do motor Waydroid (sem tocar no Android real: tudo mockado)."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from spookdroid.config import Config, Paths
from spookdroid.engines.waydroid import WaydroidEngine
from spookdroid.errors import EngineError
from spookdroid.models import Device


class WaydroidAdbTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        self.paths = Paths(data_dir=root / "data", config_file=root / "config.toml")
        self.eng = WaydroidEngine(Config(), self.paths)
        self.dev = Device(name="waydroid", engine="waydroid")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_sessao_parada(self) -> None:
        with mock.patch.object(self.eng, "_raw_status", return_value=("STOPPED", "STOPPED", None)):
            with self.assertRaises(EngineError) as ctx:
                self.eng.adb(self.dev)
        self.assertIn("não está rodando", str(ctx.exception))

    def test_sem_ip(self) -> None:
        with mock.patch.object(self.eng, "_raw_status", return_value=("RUNNING", "RUNNING", None)):
            with self.assertRaises(EngineError) as ctx:
                self.eng.adb(self.dev)
        self.assertIn("IP", str(ctx.exception))

    def test_running_e_conectado_nao_desbloqueia(self) -> None:
        # regressão: aqui havia um NameError ('container' não definido)
        with (
            mock.patch.object(self.eng, "_raw_status", return_value=("RUNNING", "RUNNING", "10.0.0.5")),
            mock.patch.object(self.eng, "_adb_path", return_value="/bin/true"),
            mock.patch("spookdroid.engines.waydroid.Adb") as adb_cls,
            mock.patch.object(self.eng, "_unfreeze") as unfreeze,
        ):
            adb_cls.return_value.get_state.return_value = "device"
            adm = self.eng.adb(self.dev)
            self.assertIs(adm, adb_cls.return_value)
            adb_cls.assert_called_once_with("10.0.0.5:5555", "/bin/true")
            unfreeze.assert_not_called()

    def test_congelado_desbloqueia_conecta(self) -> None:
        statuses = iter(
            [
                ("RUNNING", "FROZEN", "10.0.0.5"),  # chamada inicial
                ("RUNNING", "RUNNING", "10.0.0.5"),  # já descongelado
            ]
        )
        with (
            mock.patch.object(self.eng, "_raw_status", side_effect=lambda: next(statuses)),
            mock.patch.object(self.eng, "_adb_path", return_value="/bin/true"),
            mock.patch.object(self.eng, "_unfreeze", return_value=True) as unfreeze,
            mock.patch.object(self.eng, "_ensure_adb_key", return_value=True) as ensure_key,
            mock.patch("spookdroid.engines.waydroid.Adb") as adb_cls,
            mock.patch("spookdroid.engines.waydroid.time.sleep"),
        ):
            adm = adb_cls.return_value
            adm.get_state.side_effect = ["offline", "device"]
            adm.connect.return_value = "connected to 10.0.0.5:5555"
            result = self.eng.adb(self.dev)
            self.assertIs(result, adm)
            unfreeze.assert_called_once()
            ensure_key.assert_called_once()
            adm.disconnect.assert_called_once_with("10.0.0.5:5555", timeout=8)
            adm.connect.assert_called_once_with("10.0.0.5:5555", timeout=12)

    def test_wake_false_nao_desbloqueia(self) -> None:
        with (
            mock.patch.object(self.eng, "_raw_status", return_value=("RUNNING", "FROZEN", "10.0.0.5")),
            mock.patch.object(self.eng, "_adb_path", return_value="/bin/true"),
            mock.patch.object(self.eng, "_unfreeze") as unfreeze,
            mock.patch("spookdroid.engines.waydroid.Adb") as adb_cls,
        ):
            adm = self.eng.adb(self.dev, wake=False)
            self.assertIs(adm, adb_cls.return_value)
            unfreeze.assert_not_called()
            adb_cls.return_value.get_state.assert_not_called()

    def test_erro_ao_acordar(self) -> None:
        with (
            mock.patch.object(self.eng, "_raw_status", return_value=("RUNNING", "FROZEN", "10.0.0.5")),
            mock.patch.object(self.eng, "_adb_path", return_value="/bin/true"),
            mock.patch.object(self.eng, "_unfreeze", return_value=False),
            mock.patch("spookdroid.engines.waydroid.Adb"),
        ):
            with self.assertRaises(EngineError) as ctx:
                self.eng.adb(self.dev)
        self.assertIn("DBus", str(ctx.exception))

    def test_status_congelado_nao_consulta_adb(self) -> None:
        with (
            mock.patch.object(self.eng, "_waydroid", return_value="/usr/bin/waydroid"),
            mock.patch.object(self.eng, "_raw_status", return_value=("RUNNING", "FROZEN", "10.0.0.5")),
            mock.patch("spookdroid.engines.waydroid.Adb") as adb_cls,
        ):
            st = self.eng.status(self.dev)
        self.assertEqual(st.state, "frozen")
        self.assertTrue(st.running)  # sessão ativa (só o container está suspenso)
        self.assertEqual(st.serial, "10.0.0.5:5555")
        adb_cls.assert_not_called()

    def test_status_parado(self) -> None:
        with (
            mock.patch.object(self.eng, "_waydroid", return_value="/usr/bin/waydroid"),
            mock.patch.object(self.eng, "_raw_status", return_value=("STOPPED", "STOPPED", None)),
        ):
            st = self.eng.status(self.dev)
        self.assertEqual(st.state, "stopped")
        self.assertIsNone(st.serial)


if __name__ == "__main__":
    unittest.main()
