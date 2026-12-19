"""Testes de descoberta de ferramentas do Android SDK."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from spookdroid.config import Config
from spookdroid.sdk import (
    aapt2_bin,
    adb_bin,
    avd_config_path,
    avd_exists,
    avd_home,
    emulator_bin,
    find_sdk,
    image_dir,
    image_installed,
    latest_build_tools,
    list_avds,
    parse_image_id,
)


class ParseImageIdTests(unittest.TestCase):
    def test_valido(self) -> None:
        self.assertEqual(
            parse_image_id("system-images;android-36;google_apis_playstore;x86_64"),
            {"api": "36", "variant": "google_apis_playstore", "abi": "x86_64"},
        )

    def test_invalidos(self) -> None:
        for bad in (
            "",
            "system-images;android-36;x86_64",
            "system-images;android-36;google_apis_playstore;x86_64;extra",
            "platforms;android-36",
            "foo;android-36;google_apis;x86_64",
        ):
            with self.assertRaises(ValueError, msg=bad):
                parse_image_id(bad)


class SdkLayoutTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.sdk = self.root / "sdk"
        self.sdk.mkdir()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_image_dir(self) -> None:
        self.assertEqual(
            image_dir(self.sdk, "system-images;android-36;google_apis_playstore;x86_64"),
            self.sdk / "system-images" / "android-36" / "google_apis_playstore" / "x86_64",
        )
        with self.assertRaises(ValueError):
            image_dir(self.sdk, "foo;bar")

    def test_image_installed(self) -> None:
        image_id = "system-images;android-36;google_apis_playstore;x86_64"
        self.assertFalse(image_installed(self.sdk, image_id))
        self.assertFalse(image_installed(None, image_id))
        self.assertFalse(image_installed(self.sdk, "id-invalido"))
        d = image_dir(self.sdk, image_id)
        d.mkdir(parents=True)
        (d / "system.img").write_bytes(b"")  # vazio não conta
        self.assertFalse(image_installed(self.sdk, image_id))
        (d / "system.img").write_bytes(b"conteudo")
        self.assertTrue(image_installed(self.sdk, image_id))

    def test_build_tools_e_aapt2(self) -> None:
        self.assertIsNone(latest_build_tools(self.sdk))
        self.assertIsNone(latest_build_tools(None))
        bt = self.sdk / "build-tools"
        for name in ("34.0.0", "36.0.0", "100.0.0", "35.0.1"):
            (bt / name).mkdir(parents=True)
        (bt / "arquivo.txt").write_text("ignorado", encoding="utf-8")
        self.assertEqual(latest_build_tools(self.sdk), bt / "100.0.0")
        self.assertIsNone(aapt2_bin(self.sdk))
        aapt2 = bt / "100.0.0" / "aapt2"
        aapt2.write_text("#!/bin/sh\n", encoding="utf-8")
        aapt2.chmod(0o755)
        self.assertEqual(aapt2_bin(self.sdk), aapt2)

    def test_binarios(self) -> None:
        self.assertIsNone(emulator_bin(None))
        self.assertIsNone(emulator_bin(self.sdk))
        emu = self.sdk / "emulator" / "emulator"
        emu.parent.mkdir(parents=True)
        emu.write_text("#!/bin/sh\n", encoding="utf-8")
        self.assertEqual(emulator_bin(self.sdk), emu)

        adb = self.sdk / "platform-tools" / "adb"
        adb.parent.mkdir(parents=True)
        adb.write_text("#!/bin/sh\n", encoding="utf-8")
        self.assertEqual(adb_bin(self.sdk), str(adb))

    def test_find_sdk_prioridade_android_home(self) -> None:
        sdk = self.root / "meu-sdk"
        (sdk / "platform-tools").mkdir(parents=True)
        self.assertEqual(find_sdk(Config(android_home=str(sdk))), sdk)
        with mock.patch.dict(os.environ, {"ANDROID_HOME": str(sdk)}, clear=True):
            with mock.patch("spookdroid.sdk.Path.home", return_value=self.root / "vazio"):
                self.assertEqual(find_sdk(Config()), sdk)
                with mock.patch.dict(os.environ, {}, clear=True):
                    self.assertIsNone(find_sdk(Config()))


class AvdHomeTests(unittest.TestCase):
    def test_list_avds(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            (home / "foo.avd").mkdir()
            (home / "foo.avd" / "config.ini").write_text("hw.lcd.width=1080\n", encoding="utf-8")
            (home / "foo.ini").write_text("path=foo.avd\n", encoding="utf-8")
            (home / "sem_avd.ini").write_text("", encoding="utf-8")
            (home / "sem_ini.avd").mkdir()
            (home / "sem_ini.avd" / "config.ini").write_text("", encoding="utf-8")
            with mock.patch.dict(os.environ, {"ANDROID_AVD_HOME": str(home)}):
                self.assertEqual(avd_home(), home)
                self.assertEqual(list_avds(), ["foo"])
                self.assertTrue(avd_exists("foo"))
                self.assertFalse(avd_exists("sem_avd"))
                self.assertEqual(avd_config_path("foo"), home / "foo.avd" / "config.ini")

    def test_list_avds_sem_diretorio(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "nao-existe"
            with mock.patch.dict(os.environ, {"ANDROID_AVD_HOME": str(missing)}):
                self.assertEqual(list_avds(), [])


if __name__ == "__main__":
    unittest.main()
