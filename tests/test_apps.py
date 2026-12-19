"""Testes de inspeção/preparação de APKs, downloads e catálogo F-Droid."""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import tempfile
import threading
import unittest
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from spookdroid.apps import (
    FdroidIndex,
    download_file,
    inspect_apk,
    prepare_apk_source,
    sha256_file,
)
from spookdroid.config import Config, Paths
from spookdroid.errors import CatalogError, InstallError


def make_zip(path: Path, entries: dict[str, bytes]) -> Path:
    with zipfile.ZipFile(path, "w") as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return path


def make_apk(path: Path, extra: dict[str, bytes] | None = None) -> Path:
    entries = {"AndroidManifest.xml": b"manifest", "classes.dex": b"dex"}
    if extra:
        entries.update(extra)
    return make_zip(path, entries)


def make_aapt2(path: Path, output: str) -> Path:
    path.write_text("#!/bin/sh\ncat <<'FIM'\n" + output + "FIM\n", encoding="utf-8")
    path.chmod(0o755)
    return path


class FakeServer:
    """Servidor HTTP local com rotas fixas (path -> (bytes, headers))."""

    def __init__(self, routes: dict[str, tuple[bytes, dict[str, str]]]):
        self.routes = routes
        self.requests: list[str] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                outer.requests.append(self.path)
                item = outer.routes.get(self.path)
                if item is None:
                    self.send_error(404)
                    return
                body, headers = item
                self.send_response(200)
                for key, value in headers.items():
                    self.send_header(key, value)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):  # silencia logs
                pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def __enter__(self) -> "FakeServer":
        self.thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=3)

    def url(self, path: str) -> str:
        return f"http://127.0.0.1:{self.port}{path}"


class InspectApkTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_apk_sem_aapt2(self) -> None:
        apk = make_apk(self.root / "app.apk")
        info = inspect_apk(apk)
        self.assertIsNone(info.package)
        self.assertEqual(info.label, "app")
        self.assertEqual(info.path, apk)
        self.assertFalse(info.is_split)

    def test_arquivo_inexistente(self) -> None:
        with self.assertRaises(InstallError):
            inspect_apk(self.root / "nao-existe.apk")

    def test_nao_zip(self) -> None:
        bad = self.root / "falso.apk"
        bad.write_text("isto não é um zip", encoding="utf-8")
        with self.assertRaises(InstallError) as ctx:
            inspect_apk(bad)
        self.assertIn("ZIP", str(ctx.exception))

    def test_zip_sem_manifest(self) -> None:
        z = make_zip(self.root / "sem_manifest.apk", {"outra.txt": b"x"})
        with self.assertRaises(InstallError) as ctx:
            inspect_apk(z)
        self.assertIn("AndroidManifest.xml", str(ctx.exception))
        bundle = make_zip(self.root / "bundle.apk", {"qualquer": b"x"})
        with self.assertRaises(InstallError) as ctx:
            inspect_apk(bundle)
        self.assertIn("bundle", str(ctx.exception))

    def test_badging_com_aapt2(self) -> None:
        aapt2 = make_aapt2(
            self.root / "aapt2",
            "package: name='com.example.app' versionCode='42' versionName='1.2.3'\n"
            "sdkVersion:'24'\n"
            "targetSdkVersion:'34'\n"
            "application-label:'Example'\n"
            "application-label-pt-BR:'Exemplo'\n",
        )
        apk = make_apk(self.root / "app.apk")
        info = inspect_apk(apk, aapt2)
        self.assertEqual(info.package, "com.example.app")
        self.assertEqual(info.label, "Exemplo")  # prefere pt-BR
        self.assertEqual(info.version, "1.2.3")
        self.assertEqual(info.version_code, 42)
        self.assertEqual(info.min_sdk, "24")
        self.assertEqual(info.target_sdk, "34")
        self.assertFalse(info.is_split)

    def test_badging_split(self) -> None:
        aapt2 = make_aapt2(
            self.root / "aapt2-split",
            "package: name='com.example.app' versionCode='42' versionName='1.2.3' split='config.arm64_v8a'\n"
            "application-label:'Example'\n",
        )
        apk = make_apk(self.root / "split.apk")
        info = inspect_apk(apk, aapt2)
        self.assertTrue(info.is_split)
        self.assertEqual(info.split_name, "config.arm64_v8a")

    def test_aapt2_falhando_cai_no_fallback(self) -> None:
        aapt2 = self.root / "aapt2-ruim"
        aapt2.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
        aapt2.chmod(0o755)
        info = inspect_apk(make_apk(self.root / "app.apk"), aapt2)
        self.assertIsNone(info.package)
        self.assertEqual(info.label, "app")


class PrepareApkSourceTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.work = self.root / "tmp"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_apk_unico(self) -> None:
        apk = make_apk(self.root / "unico.apk")
        bundle = prepare_apk_source(apk, self.work)
        self.assertEqual(bundle.kind, "apk")
        self.assertEqual(bundle.apks, [apk])
        self.assertEqual(bundle.obbs, [])
        self.assertIsNone(bundle.cleanup_dir)
        bundle.cleanup()  # não deve falhar

    def test_xapk_com_splits_e_obb(self) -> None:
        aapt2 = make_aapt2(
            self.root / "aapt2",
            "package: name='com.example.game' versionCode='7' versionName='0.7'\n"
            "application-label:'Jogo Exemplo'\n",
        )
        apk_base = make_apk(self.root / "base_src.apk", {"base": b"1"})
        apk_split = make_apk(self.root / "split_src.apk", {"split": b"1"})
        bundle_path = make_zip(
            self.root / "jogo.xapk",
            {
                "manifest.json": b"{}",
                "com.example.game.apk": apk_base.read_bytes(),
                "config.arm64_v8a.apk": apk_split.read_bytes(),
                "Android/obb/com.example.game/main.7.com.example.game.obb": b"obb-grande",
                "icon.png": b"png",
            },
        )
        bundle = prepare_apk_source(bundle_path, self.work, aapt2)
        try:
            self.assertEqual(bundle.kind, "xapk")
            self.assertEqual(len(bundle.apks), 2)
            self.assertTrue(all(p.exists() for p in bundle.apks))
            self.assertEqual([p.name for p in bundle.apks], ["com.example.game.apk", "config.arm64_v8a.apk"])
            self.assertEqual(len(bundle.obbs), 1)
            pkg, obb_path = bundle.obbs[0]
            self.assertEqual(pkg, "com.example.game")
            self.assertEqual(obb_path.name, "main.7.com.example.game.obb")
            self.assertEqual(obb_path.read_bytes(), b"obb-grande")
            self.assertEqual(bundle.meta.package, "com.example.game")
            self.assertEqual(bundle.meta.label, "Jogo Exemplo")
            self.assertIsNotNone(bundle.cleanup_dir)
            cleanup_dir = bundle.cleanup_dir
        finally:
            bundle.cleanup()
        self.assertFalse(cleanup_dir.exists())
        self.assertIsNone(bundle.cleanup_dir)

    def test_apks_prefere_splits(self) -> None:
        apk_base = make_apk(self.root / "base_src.apk")
        apk_split = make_apk(self.root / "split_src.apk")
        bundle_path = make_zip(
            self.root / "app.apks",
            {
                "toc.pb": b"\x00\x01",
                "splits/base-master.apk": apk_base.read_bytes(),
                "splits/base-arm64_v8a.apk": apk_split.read_bytes(),
                "standalone/universal.apk": apk_base.read_bytes(),
            },
        )
        bundle = prepare_apk_source(bundle_path, self.work)
        try:
            self.assertEqual(bundle.kind, "apks")
            rel = sorted(str(p.relative_to(bundle.cleanup_dir)) for p in bundle.apks)
            self.assertEqual(rel, ["splits/base-arm64_v8a.apk", "splits/base-master.apk"])
            self.assertEqual(bundle.obbs, [])
            # sem aapt2, o "base" é escolhido pelo nome
            self.assertEqual(bundle.meta.path.name, "base-master.apk")
        finally:
            bundle.cleanup()

    def test_path_traversal_ignorado(self) -> None:
        apk = make_apk(self.root / "ok.apk")
        bundle_path = make_zip(
            self.root / "malicioso.xapk",
            {
                "../../fora.apk": apk.read_bytes(),
                "sub/../../../fora2.apk": apk.read_bytes(),
                "bom.apk": apk.read_bytes(),
            },
        )
        bundle = prepare_apk_source(bundle_path, self.work)
        try:
            self.assertEqual([p.name for p in bundle.apks], ["bom.apk"])
            self.assertFalse((self.root / "fora.apk").exists())
            self.assertFalse((self.root / "fora2.apk").exists())
        finally:
            bundle.cleanup()
        self.assertEqual(list(self.root.rglob("fora*.apk")), [])
        self.assertEqual(list(self.root.parent.glob("fora*.apk")), [])

    def test_bundle_invalido(self) -> None:
        bad = self.root / "ruim.xapk"
        bad.write_text("não é zip", encoding="utf-8")
        with self.assertRaises(InstallError):
            prepare_apk_source(bad, self.work)

        sem_apk = make_zip(self.root / "vazio.apks", {"manifest.json": b"{}", "icon.png": b"x"})
        with self.assertRaises(InstallError):
            prepare_apk_source(sem_apk, self.work)
        self.assertEqual(list(self.work.glob("bundle-*")), [])


class DownloadTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.dest = self.root / "cache"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_download_com_sha256_e_cache(self) -> None:
        payload = b"conteudo do apk" * 100
        digest = hashlib.sha256(payload).hexdigest()
        with FakeServer({"/app.apk": (payload, {})}) as srv:
            path = download_file(
                srv.url("/app.apk"), self.dest, filename="app.apk", sha256=digest, expected_size=len(payload)
            )
            self.assertEqual(path, self.dest / "app.apk")
            self.assertEqual(path.read_bytes(), payload)
            self.assertEqual(len(srv.requests), 1)
            # segunda vez usa o cache (mesmo se o servidor não tiver mais o arquivo)
            srv.routes.pop("/app.apk")
            again = download_file(srv.url("/app.apk"), self.dest, filename="app.apk", sha256=digest)
            self.assertEqual(again, path)
            self.assertEqual(len(srv.requests), 1)

    def test_sha_invalido_remove_arquivo(self) -> None:
        with FakeServer({"/x.apk": (b"abc", {})}) as srv:
            with self.assertRaises(InstallError) as ctx:
                download_file(srv.url("/x.apk"), self.dest, filename="x.apk", sha256="0" * 64)
            self.assertIn("sha256", str(ctx.exception))
        self.assertFalse((self.dest / "x.apk").exists())
        self.assertFalse((self.dest / "x.apk.part").exists())

    def test_tamanho_incompleto(self) -> None:
        with FakeServer({"/y.apk": (b"abc", {})}) as srv:
            with self.assertRaises(InstallError) as ctx:
                download_file(srv.url("/y.apk"), self.dest, filename="y.apk", expected_size=999)
            self.assertIn("incompleto", str(ctx.exception))
        self.assertFalse((self.dest / "y.apk").exists())

    def test_erro_http(self) -> None:
        with FakeServer({}) as srv:
            with self.assertRaises(InstallError):
                download_file(srv.url("/nao-existe.apk"), self.dest, filename="nao.apk")
        self.assertFalse((self.dest / "nao.apk").exists())

    def test_nome_seguro(self) -> None:
        with FakeServer({"/ok.apk": (b"dados", {})}) as srv:
            path = download_file(srv.url("/ok.apk"), self.dest, filename="../../etc/passwd")
            self.assertEqual(path.parent, self.dest)
            self.assertEqual(path.name, "passwd")
        self.assertEqual(sha256_file(path), hashlib.sha256(b"dados").hexdigest())


FDROID_INDEX = {
    "packages": {
        "org.fdroid.fdroid": {
            "metadata": {
                "name": {"pt-BR": "F-Droid", "en-US": "F-Droid"},
                "summary": {"pt-BR": "Cliente de apps livres", "en": "Free app client"},
                "license": "GPL-3.0-or-later",
            },
            "versions": {
                "antigo": {
                    "added": 100,
                    "file": {
                        "name": "org.fdroid.fdroid_2000000.apk",
                        "size": 10,
                        "sha256": "aa" * 32,
                    },
                    "manifest": {"versionCode": 2000000, "versionName": "2.0"},
                },
                "novo": {
                    "added": 200,
                    "file": {
                        "name": "org.fdroid.fdroid_2000053.apk",
                        "size": 20,
                        "sha256": "bb" * 32,
                    },
                    "manifest": {"versionCode": 2000053, "versionName": "2.0.3"},
                },
            },
        },
        "org.fdroid.fdroid.privileged": {
            "metadata": {
                "name": "F-Droid Privileged Extension",
                "summary": "Extensão privilegiada do F-Droid",
                "license": "GPL-3.0-or-later",
            },
            "versions": {
                "v1": {
                    "added": 1,
                    "file": {"name": "org.fdroid.fdroid.privileged_1.apk", "size": 5, "sha256": "cc" * 32},
                    "manifest": {"versionCode": 1, "versionName": "0.2"},
                }
            },
        },
        "com.example.notes": {
            "metadata": {
                "name": "Notes",
                "summary": "Simple notes",
                "license": "MIT",
            },
            "versions": {
                "v1": {
                    "added": 10,
                    "file": {"name": "com.example.notes_1.apk", "size": 4, "sha256": "dd" * 32},
                    "manifest": {"versionCode": 1, "versionName": "1.0"},
                }
            },
        },
        "com.example.notepad": {
            "metadata": {"name": "Notepad", "summary": "Outro bloco de notas"},
            "versions": {
                "v1": {
                    "added": 10,
                    "file": {"name": "com.example.notepad_1.apk", "size": 4, "sha256": "ee" * 32},
                    "manifest": {"versionCode": 1, "versionName": "1.0"},
                }
            },
        },
        "com.example.alemanha": {
            "metadata": {"name": {"de": "Nur Deutsch"}, "summary": {"de": "Beschreibung"}},
            "versions": {
                "v1": {
                    "file": {"name": "alemanha.apk", "size": 1, "sha256": "ff" * 32},
                    "manifest": {"versionCode": 3, "versionName": "3.0"},
                }
            },
        },
        "com.example.sem_arquivo": {
            "metadata": {"name": "Sem arquivo"},
            "versions": {"v1": {"manifest": {"versionCode": 9, "versionName": "9"}}},
        },
    }
}


class FdroidIndexTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.paths = Paths(data_dir=self.root / "data", config_file=self.root / "config.toml")
        self.cfg = Config(fdroid_repo_url="https://exemplo.test/repo/")
        self.paths.cache_dir.mkdir(parents=True, exist_ok=True)
        self.paths.index_file.write_text(json.dumps(FDROID_INDEX), encoding="utf-8")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_carrega_indice_local_e_versao_mais_nova(self) -> None:
        idx = FdroidIndex(self.paths, self.cfg)
        self.assertFalse(idx._stale())
        idx.ensure_index()
        app = idx.get("org.fdroid.fdroid")
        self.assertIsNotNone(app)
        assert app is not None
        self.assertEqual(app.label, "F-Droid")
        self.assertEqual(app.summary, "Cliente de apps livres")
        self.assertEqual(app.version, "2.0.3")
        self.assertEqual(app.version_code, 2000053)
        self.assertEqual(app.filename, "org.fdroid.fdroid_2000053.apk")
        self.assertEqual(app.download_url, "https://exemplo.test/repo/org.fdroid.fdroid_2000053.apk")
        self.assertEqual(app.sha256, "bb" * 32)
        self.assertEqual(app.size, 20)
        self.assertEqual(app.source, "fdroid")
        self.assertEqual(app.license, "GPL-3.0-or-later")
        self.assertIsNone(idx.get("nao.existe"))

    def test_fallback_de_idioma_e_entradas_incompletas(self) -> None:
        idx = FdroidIndex(self.paths, self.cfg)
        alemanha = idx.get("com.example.alemanha")
        assert alemanha is not None
        self.assertEqual(alemanha.label, "Nur Deutsch")
        self.assertEqual(alemanha.summary, "Beschreibung")
        self.assertEqual(alemanha.version_code, 3)
        self.assertEqual(alemanha.license, "")
        self.assertIsNone(idx.get("com.example.sem_arquivo"))  # versão sem arquivo é ignorada

    def test_busca_e_ranking(self) -> None:
        idx = FdroidIndex(self.paths, self.cfg)
        results = idx.search("fdroid")
        self.assertGreaterEqual(len(results), 2)
        self.assertEqual(results[0].package, "org.fdroid.fdroid")
        self.assertEqual([a.package for a in idx.search("fdroid", limit=1)], ["org.fdroid.fdroid"])
        self.assertEqual(idx.search("   "), [])
        self.assertEqual(idx.search("zzzz-inexistente"), [])
        notes = idx.search("bloco de notas")
        self.assertEqual([a.package for a in notes], ["com.example.notepad"])
        self.assertEqual([a.package for a in idx.search("cliente")], ["org.fdroid.fdroid"])

    def test_resolve(self) -> None:
        idx = FdroidIndex(self.paths, self.cfg)
        self.assertEqual(idx.resolve("org.fdroid.fdroid").package, "org.fdroid.fdroid")
        self.assertEqual(idx.resolve("Notes").package, "com.example.notes")
        with self.assertRaises(CatalogError) as ctx:
            idx.resolve("note")
        msg = str(ctx.exception)
        self.assertIn("com.example.notepad", msg)
        self.assertIn("com.example.notes", msg)
        with self.assertRaises(CatalogError):
            idx.resolve("inexistente-xyz")

    def test_ensure_index_baixa_quando_ausente_ou_velho(self) -> None:
        self.paths.index_file.unlink()
        body = gzip.compress(json.dumps(FDROID_INDEX).encode("utf-8"))
        with FakeServer({"/index-v2.json": (body, {"Content-Encoding": "gzip"})}) as srv:
            self.cfg.fdroid_index_url = srv.url("/index-v2.json")
            idx = FdroidIndex(self.paths, self.cfg)
            self.assertTrue(idx._stale())
            idx.ensure_index()
            self.assertEqual(idx.get("com.example.notes").label, "Notes")  # type: ignore[union-attr]
            self.assertTrue(self.paths.index_file.is_file())
            self.assertEqual(len(srv.requests), 1)

            # índice velho -> baixa de novo (agora sem gzip e com dados diferentes)
            old = 1_000_000_000
            os.utime(self.paths.index_file, (old, old))
            novo = {"packages": {"com.novo.app": FDROID_INDEX["packages"]["com.example.notes"]}}
            srv.routes["/index-v2.json"] = (json.dumps(novo).encode("utf-8"), {})
            idx2 = FdroidIndex(self.paths, self.cfg)
            self.assertTrue(idx2._stale())
            idx2.ensure_index()
            self.assertIsNotNone(idx2.get("com.novo.app"))
            self.assertEqual(len(srv.requests), 2)

    def test_refresh_falhando_usa_cache(self) -> None:
        with FakeServer({}) as srv:
            self.cfg.fdroid_index_url = srv.url("/index-v2.json")
            idx = FdroidIndex(self.paths, self.cfg)
            idx.ensure_index(refresh=True)  # 404 -> mantém o cache local
            self.assertIsNotNone(idx.get("org.fdroid.fdroid"))

    def test_fetch_verifica_sha256(self) -> None:
        apk_bytes = b"apk de mentira"
        sha = hashlib.sha256(apk_bytes).hexdigest()
        data = json.loads(json.dumps(FDROID_INDEX))
        data["packages"]["com.example.notes"]["versions"]["v1"]["file"].update(
            {"name": "com.example.notes_1.apk", "size": len(apk_bytes), "sha256": sha}
        )
        # índice "velho" com o sha correto
        self.paths.index_file.unlink()
        with FakeServer(
            {
                "/index-v2.json": (json.dumps(data).encode("utf-8"), {}),
                "/com.example.notes_1.apk": (apk_bytes, {}),
            }
        ) as srv:
            self.cfg.fdroid_index_url = srv.url("/index-v2.json")
            self.cfg.fdroid_repo_url = srv.url("")
            idx = FdroidIndex(self.paths, self.cfg)
            idx.ensure_index()
            app = idx.resolve("com.example.notes")
            path = idx.fetch(app)
            self.assertEqual(path, self.paths.apk_cache / "com.example.notes_1.apk")
            self.assertEqual(path.read_bytes(), apk_bytes)
            # segunda chamada usa cache (não baixa de novo)
            idx.fetch(app)
            self.assertEqual(srv.requests.count("/com.example.notes_1.apk"), 1)

    def test_fetch_sha_invalido(self) -> None:
        data = json.loads(json.dumps(FDROID_INDEX))
        data["packages"]["com.example.notes"]["versions"]["v1"]["file"].update(
            {"name": "com.example.notes_ruim.apk", "size": 999, "sha256": "0" * 64}
        )
        self.paths.index_file.write_text(json.dumps(data), encoding="utf-8")
        with FakeServer({"/com.example.notes_ruim.apk": (b"bytes", {})}) as srv:
            self.cfg.fdroid_repo_url = srv.url("")
            idx = FdroidIndex(self.paths, self.cfg)
            app = idx.resolve("com.example.notes")
            with self.assertRaises(CatalogError):
                idx.fetch(app)
        self.assertFalse((self.paths.apk_cache / "com.example.notes_ruim.apk").exists())


if __name__ == "__main__":
    unittest.main()
