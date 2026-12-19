"""Testes da CLI: parser, ajuda, versão e ausência de dependências externas."""

from __future__ import annotations

import os
import subprocess
import sys
import unittest
from io import StringIO
from pathlib import Path

from spookdroid import __version__
from spookdroid.cli import _build_parser
from spookdroid.term import Console, panel, table

ROOT = Path(__file__).resolve().parents[1]
LAUNCHER = ROOT / "bin" / "spookdroid"


class CliSubprocessTests(unittest.TestCase):
    def run_cli(self, *args: str) -> subprocess.CompletedProcess:
        env = dict(os.environ)
        env["NO_COLOR"] = "1"
        # -S desliga site-packages: se a CLI importar algo de terceiros, falha
        return subprocess.run(
            [sys.executable, "-S", str(LAUNCHER), *args],
            capture_output=True,
            text=True,
            timeout=30,
            cwd=str(ROOT),
            env=env,
        )

    def test_version_sem_site_packages(self) -> None:
        cp = self.run_cli("--version")
        self.assertEqual(cp.returncode, 0, cp.stderr)
        self.assertEqual(cp.stdout.strip(), f"spookdroid {__version__}")

    def test_import_sem_site_packages(self) -> None:
        cp = subprocess.run(
            [sys.executable, "-S", "-c", "import spookdroid.cli; print('ok')"],
            capture_output=True,
            text=True,
            timeout=30,
            cwd=str(ROOT),
        )
        self.assertEqual(cp.returncode, 0, cp.stderr)
        self.assertEqual(cp.stdout.strip(), "ok")

    def test_help(self) -> None:
        cp = self.run_cli("--help")
        self.assertEqual(cp.returncode, 0, cp.stderr)
        for name in ("doctor", "create", "start", "stop", "store", "install", "search", "get", "config"):
            self.assertIn(name, cp.stdout)
        self.assertNotIn("waydroid", cp.stdout.lower())

    def test_sem_args_mostra_ajuda(self) -> None:
        cp = self.run_cli()
        self.assertEqual(cp.returncode, 0)
        self.assertIn("usage:", cp.stdout.lower())

    def test_ajuda_de_subcomando(self) -> None:
        cp = self.run_cli("create", "--help")
        self.assertEqual(cp.returncode, 0, cp.stderr)
        self.assertIn("--image", cp.stdout)
        self.assertIn("--profile", cp.stdout)

    def test_comando_desconhecido(self) -> None:
        cp = self.run_cli("nao-existe")
        self.assertEqual(cp.returncode, 2)
        self.assertIn("invalid choice", cp.stderr)


class CliParserTests(unittest.TestCase):
    def setUp(self) -> None:
        self.parser = _build_parser()

    def test_shell_com_remainder(self) -> None:
        args = self.parser.parse_args(["shell", "-d", "pixel", "getprop", "ro.build.version.release"])
        self.assertEqual(args.command, "shell")
        self.assertEqual(args.device, "pixel")
        self.assertEqual(args.cmd, ["getprop", "ro.build.version.release"])

        args = self.parser.parse_args(["shell", "-d", "pixel", "--", "pm list packages | grep google"])
        self.assertEqual(args.device, "pixel")
        self.assertEqual(args.cmd, ["--", "pm list packages | grep google"])

        args = self.parser.parse_args(["shell"])
        self.assertEqual(args.device, None)
        self.assertEqual(args.cmd, [])

    def test_install_flags(self) -> None:
        args = self.parser.parse_args(["install", "a.apk", "b.xapk", "-d", "pixel", "--no-grant"])
        self.assertEqual(args.targets, ["a.apk", "b.xapk"])
        self.assertEqual(args.device, "pixel")
        self.assertTrue(args.reinstall)
        self.assertFalse(args.grant)
        args = self.parser.parse_args(["install", "a.apk", "--no-reinstall"])
        self.assertFalse(args.reinstall)

    def test_apps_flags(self) -> None:
        args = self.parser.parse_args(["apps", "pixel", "--all", "--filter", "fdroid"])
        self.assertEqual(args.device, "pixel")
        self.assertTrue(args.all_apps)
        self.assertEqual(args.filter_, "fdroid")

    def test_get_flags(self) -> None:
        args = self.parser.parse_args(["get", "fdroid", "-l", "--refresh", "-d", "pixel"])
        self.assertEqual(args.target, "fdroid")
        self.assertTrue(args.launch_app)
        self.assertTrue(args.refresh)
        self.assertEqual(args.device, "pixel")

    def test_config_subcomandos(self) -> None:
        args = self.parser.parse_args(["config", "set", "avd_ram_mb", "2048"])
        self.assertEqual(args.command, "config")
        self.assertEqual(args.config_command, "set")
        self.assertEqual(args.key, "avd_ram_mb")
        self.assertEqual(args.value, "2048")
        args = self.parser.parse_args(["config"])
        self.assertEqual(args.command, "config")
        self.assertIsNone(args.config_command)


class TermTests(unittest.TestCase):
    def test_table_alinhada_e_truncada(self) -> None:
        buf = StringIO()
        out = Console(buf)
        table(
            ["Nome", "Resumo"],
            [["a", "resumo muito longo"], ["bbb", "ok"]],
            title="Título",
            max_widths=[None, 6],
            out=out,
        )
        text = buf.getvalue()
        lines = text.splitlines()
        self.assertEqual(lines[0], "Título")
        self.assertEqual(lines[1].split(), ["Nome", "Resumo"])
        self.assertTrue(lines[2].startswith("----"))
        self.assertIn("resum…", text)
        self.assertIn("bbb", text)
        # cabeçalho e separador têm a mesma largura
        self.assertEqual(len(lines[1]), len(lines[2]))

    def test_panel(self) -> None:
        buf = StringIO()
        out = Console(buf)
        panel("Título", [("Chave", "Valor"), "linha solta"], out=out)
        text = buf.getvalue()
        self.assertIn("Título", text)
        self.assertIn("Chave", text)
        self.assertIn("Valor", text)
        self.assertIn("linha solta", text)
        self.assertGreaterEqual(text.count("───"), 2)

    def test_console_sem_cor_fora_de_tty(self) -> None:
        buf = StringIO()
        out = Console(buf)
        out.print("oi", color="red")
        self.assertEqual(buf.getvalue(), "oi\n")
        out.update("status")
        out.clear_line()
        self.assertEqual(buf.getvalue(), "oi\n")


if __name__ == "__main__":
    unittest.main()
