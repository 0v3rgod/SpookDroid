"""Testes auxiliares do motor AVD (parsing/overlays de tela)."""

from __future__ import annotations

import unittest

from spookdroid.engines.avd import cutout_overlays


class CutoutOverlaysTests(unittest.TestCase):
    def test_seleciona_somente_emulacao_ativa(self) -> None:
        listing = "\n".join(
            [
                "[x] com.android.internal.emulation.pixel_7",
                "[ ] com.android.internal.emulation.pixel_8",
                "[x] com.android.systemui.emulation.pixel_7",
                "[x] com.android.internal.ranchu.commonoverlay",
                "[x] com.android.theme.font.notoserifsource",
            ]
        )
        self.assertEqual(
            cutout_overlays(listing),
            [
                "com.android.internal.emulation.pixel_7",
                "com.android.systemui.emulation.pixel_7",
            ],
        )

    def test_sem_overlays_ativos(self) -> None:
        listing = (
            "[ ] com.android.internal.emulation.pixel_7\n"
            "[x] com.android.internal.ranchu.commonoverlay\n"
        )
        self.assertEqual(cutout_overlays(listing), [])
        self.assertEqual(cutout_overlays(""), [])


if __name__ == "__main__":
    unittest.main()
