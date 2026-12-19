"""Testes de configuração e do registro de dispositivos/metadados."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from spookdroid.config import (
    Config,
    Paths,
    config_as_dict,
    load_config,
    save_config,
    set_config_value,
)
from spookdroid.errors import DeviceError
from spookdroid.models import Device
from spookdroid.registry import Registry


class ConfigTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.paths = Paths(data_dir=self.root / "data", config_file=self.root / "config.toml")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_defaults_sem_arquivo(self) -> None:
        cfg = load_config(self.paths)
        self.assertIsNone(cfg.default_device)
        self.assertEqual(cfg.default_engine, "avd")
        self.assertEqual(cfg.avd_gpu, "auto")
        self.assertEqual(cfg.cache_ttl_hours, 24)
        self.assertEqual(cfg.fdroid_index_url, "https://f-droid.org/repo/index-v2.json")

    def test_roundtrip_save_load(self) -> None:
        cfg = Config(
            default_device="pixel",
            default_engine="waydroid",
            android_home="/opt/android",
            avd_image="system-images;android-34;google_apis;x86_64",
            avd_ram_mb=2048,
            avd_cores=2,
            avd_gpu="host",
            cache_ttl_hours=6,
        )
        save_config(cfg, self.paths)
        self.assertTrue(self.paths.config_file.is_file())
        loaded = load_config(self.paths)
        self.assertEqual(loaded, cfg)

    def test_none_omitido_e_string_vazia_vira_none(self) -> None:
        cfg = Config(default_device=None)
        save_config(cfg, self.paths)
        text = self.paths.config_file.read_text(encoding="utf-8")
        self.assertNotIn("default_device", text)
        # valor vazio escrito à mão é tratado como "automático" (None)
        self.paths.config_file.write_text(
            '[core]\ndefault_device = ""\nandroid_home = ""\n', encoding="utf-8"
        )
        loaded = load_config(self.paths)
        self.assertIsNone(loaded.default_device)
        self.assertIsNone(loaded.android_home)

    def test_set_config_value(self) -> None:
        cfg = load_config(self.paths)
        set_config_value(cfg, "avd_ram_mb", "2048", self.paths)
        self.assertEqual(cfg.avd_ram_mb, 2048)
        self.assertEqual(load_config(self.paths).avd_ram_mb, 2048)

        set_config_value(cfg, "default_device", "pixel", self.paths)
        self.assertEqual(load_config(self.paths).default_device, "pixel")

        set_config_value(cfg, "default_device", "none", self.paths)
        self.assertIsNone(cfg.default_device)
        self.assertIsNone(load_config(self.paths).default_device)

    def test_set_config_value_erros(self) -> None:
        cfg = load_config(self.paths)
        with self.assertRaises(KeyError):
            set_config_value(cfg, "chave_inexistente", "1", self.paths)
        with self.assertRaises(ValueError):
            set_config_value(cfg, "avd_cores", "muitos", self.paths)

    def test_config_as_dict(self) -> None:
        data = config_as_dict(Config(default_device="x"))
        self.assertEqual(data["default_device"], "x")
        self.assertIn("avd_gpu", data)
        self.assertNotIn("devices_file", data)


class RegistryTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.paths = Paths(data_dir=self.root / "data", config_file=self.root / "config.toml")
        self.paths.data_dir.mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_add_get_remove_persistencia(self) -> None:
        reg = Registry(self.paths)
        self.assertEqual(reg.names(), [])
        dev = Device(name="pixel", engine="avd", profile={"avd_name": "spookdroid_pixel", "api": "36"})
        reg.add(dev)
        self.assertEqual(reg.get("pixel").engine, "avd")
        self.assertEqual(reg.get("pixel").profile["api"], "36")

        reg2 = Registry(self.paths)
        self.assertEqual(reg2.get("pixel").profile["avd_name"], "spookdroid_pixel")
        self.assertEqual(reg2.get("pixel").name, "pixel")

        with self.assertRaises(DeviceError):
            reg.add(Device(name="pixel", engine="avd"))
        reg.add(Device(name="pixel", engine="avd", profile={"avd_name": "outro"}), replace=True)
        self.assertEqual(reg.get("pixel").profile["avd_name"], "outro")

        reg.remove("pixel")
        self.assertEqual(Registry(self.paths).names(), [])
        with self.assertRaises(DeviceError):
            reg.get("pixel")
        with self.assertRaises(DeviceError):
            reg.remove("pixel")

    def test_meta(self) -> None:
        reg = Registry(self.paths)
        self.assertEqual(reg.get_meta("org.fdroid.fdroid"), {})
        reg.set_meta("org.fdroid.fdroid", label="F-Droid", version="2.0.3", source="fdroid")
        meta = reg.get_meta("org.fdroid.fdroid")
        self.assertEqual(meta["label"], "F-Droid")
        self.assertEqual(meta["version"], "2.0.3")
        self.assertEqual(meta["source"], "fdroid")
        self.assertIn("updated_at", meta)
        # campos None não sobrescrevem valores existentes
        reg.set_meta("org.fdroid.fdroid", label=None, version="2.0.4")
        reloaded = Registry(self.paths).get_meta("org.fdroid.fdroid")
        self.assertEqual(reloaded["label"], "F-Droid")
        self.assertEqual(reloaded["version"], "2.0.4")
        # get_meta devolve cópia
        reloaded["label"] = "outro"
        self.assertEqual(reg.get_meta("org.fdroid.fdroid")["label"], "F-Droid")

    def test_registro_invalido(self) -> None:
        self.paths.devices_file.write_text("[1, 2, 3]", encoding="utf-8")
        with self.assertRaises(DeviceError):
            Registry(self.paths)
        self.paths.devices_file.write_text(
            json.dumps({"devices": {"x": {"engine": "avd"}}}), encoding="utf-8"
        )
        with self.assertRaises(DeviceError):
            Registry(self.paths)


if __name__ == "__main__":
    unittest.main()
