"""Aquisição e preparação de APKs: arquivo local, URL, bundles (.xapk/.apks/.apkm) e F-Droid."""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import re
import shutil
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path

from rich.console import Console
from rich.progress import (
    BarColumn,
    DownloadColumn,
    Progress,
    TextColumn,
    TimeRemainingColumn,
    TransferSpeedColumn,
)

from .config import Config, Paths
from .errors import CatalogError, InstallError, SpookDroidError
from .models import USER_AGENT, ApkInfo, AppInfo
from .sdk import aapt2_bin, find_sdk
from .util import human_size, run, safe_filename


# --------------------------------------------------------------------------- APK
def aapt2_for(cfg: Config) -> Path | None:
    return aapt2_bin(find_sdk(cfg))


def badging(apk: Path, aapt2: Path | None) -> dict | None:
    """Lê metadados do APK com `aapt2 dump badging` (se disponível)."""
    if not aapt2:
        return None
    try:
        cp = run([str(aapt2), "dump", "badging", str(apk)], timeout=90)
    except SpookDroidError:
        return None
    if cp.returncode != 0 or not cp.stdout:
        return None
    out = cp.stdout
    first = out.splitlines()[0] if out else ""
    match = re.search(r"package: name='([^']*)' versionCode='([^']*)' versionName='([^']*)'", first)
    if not match:
        return None
    info: dict = {
        "package": match.group(1),
        "version_code": int(match.group(2)) if match.group(2).isdigit() else None,
        "version": match.group(3),
        "split": None,
        "label": None,
        "min_sdk": None,
        "target_sdk": None,
    }
    split = re.search(r"split='([^']*)'", first)
    if split:
        info["split"] = split.group(1)
    # rótulo: prefere pt-BR/pt, senão o padrão
    for pattern in (r"^application-label-pt-BR:'(.*)'$", r"^application-label-pt:'(.*)'$", r"^application-label:'(.*)'$"):
        label = re.search(pattern, out, re.M)
        if label:
            info["label"] = label.group(1)
            break
    for field in ("min_sdk", "target_sdk"):
        pattern = r"^sdkVersion:'(\d+)'$" if field == "min_sdk" else r"^targetSdkVersion:'(\d+)'$"
        found = re.search(pattern, out, re.M)
        if found:
            info[field] = found.group(1)
    return info


def inspect_apk(path: Path, aapt2: Path | None = None) -> ApkInfo:
    path = Path(path)
    if not path.is_file():
        raise InstallError(f"arquivo não encontrado: {path}")
    if not zipfile.is_zipfile(path):
        raise InstallError(f"não é um APK válido (não é um arquivo ZIP): {path.name}")
    try:
        with zipfile.ZipFile(path) as zf:
            names = set(zf.namelist())
    except zipfile.BadZipFile as exc:
        raise InstallError(f"APK corrompido ({path.name}): {exc}") from exc
    if "AndroidManifest.xml" not in names:
        hint = " (parece um bundle: use .xapk/.apks/.apkm ou instale o arquivo original)" if path.suffix.lower() == ".apk" else ""
        raise InstallError(f"ZIP sem AndroidManifest.xml — não é um APK: {path.name}{hint}")
    info = badging(path, aapt2)
    if info:
        return ApkInfo(
            package=info["package"],
            label=info.get("label") or path.stem,
            version=info.get("version"),
            version_code=info.get("version_code"),
            min_sdk=info.get("min_sdk"),
            target_sdk=info.get("target_sdk"),
            path=path,
            is_split=bool(info.get("split")),
            split_name=info.get("split"),
        )
    return ApkInfo(package=None, label=path.stem, path=path)


@dataclass
class PreparedBundle:
    kind: str
    apks: list[Path]
    obbs: list[tuple[str, Path]]
    meta: ApkInfo
    cleanup_dir: Path | None = None

    def cleanup(self) -> None:
        if self.cleanup_dir:
            shutil.rmtree(self.cleanup_dir, ignore_errors=True)
            self.cleanup_dir = None


def _safe_extract_member(zf: zipfile.ZipFile, member: zipfile.ZipInfo, dest: Path) -> bool:
    name = member.filename.replace("\\", "/")
    target = (dest / name).resolve()
    try:
        if os.path.commonpath([str(dest.resolve()), str(target)]) != str(dest.resolve()):
            return False
    except ValueError:
        return False
    target.parent.mkdir(parents=True, exist_ok=True)
    with zf.open(member) as src, open(target, "wb") as dst:
        shutil.copyfileobj(src, dst)
    return True


def prepare_apk_source(path: Path, work_root: Path, aapt2: Path | None = None) -> PreparedBundle:
    """Valida e prepara um APK único ou um bundle com splits (+ OBBs)."""
    path = Path(path)
    suffix = path.suffix.lower()
    if suffix not in (".xapk", ".apks", ".apkm", ".zip"):
        info = inspect_apk(path, aapt2)
        return PreparedBundle(kind="apk", apks=[path], obbs=[], meta=info)

    if not zipfile.is_zipfile(path):
        raise InstallError(f"bundle inválido (não é um ZIP): {path.name}")
    work_root.mkdir(parents=True, exist_ok=True)
    dest = Path(tempfile.mkdtemp(prefix="bundle-", dir=str(work_root)))
    try:
        with zipfile.ZipFile(path) as zf:
            for member in zf.infolist():
                if member.is_dir():
                    continue
                name = member.filename.replace("\\", "/")
                lowered = name.lower()
                is_apk = lowered.endswith(".apk")
                is_obb = "/android/obb/" in "/" + lowered
                if is_apk or is_obb:
                    _safe_extract_member(zf, member, dest)
        all_apks = sorted(dest.rglob("*.apk"))
        if not all_apks:
            raise InstallError(f"nenhum APK encontrado dentro de {path.name}")
        # bundles .apks/.apkm podem trazer splits/ e standalones/: se há splits, usa só os splits
        split_apks = [p for p in all_apks if "splits" in p.relative_to(dest).parts]
        candidates = split_apks or all_apks

        infos: dict[Path, ApkInfo] = {}
        base_path: Path | None = None
        base_info: ApkInfo | None = None
        for apk in candidates:
            try:
                info = inspect_apk(apk, aapt2)
            except InstallError:
                continue
            infos[apk] = info
            if info.package and not info.is_split:
                base_path, base_info = apk, info
                break
        if base_path is None:
            # sem aapt2 não dá para saber qual split é o base pelo badging:
            # prioriza nomes exatos "base.apk"/"base-master.apk" e depois "base-*"
            def _base_rank(p: Path) -> tuple[int, str]:
                name = p.name.lower()
                if name in ("base.apk", "base-master.apk"):
                    return (0, name)
                if name.startswith("base-") or name.startswith("base."):
                    return (1, name)
                return (2, name)

            ranked = sorted(candidates, key=_base_rank)
            base_path = ranked[0] if _base_rank(ranked[0])[0] < 2 else candidates[0]
            base_info = infos.get(base_path) or inspect_apk(base_path, aapt2)

        obbs: list[tuple[str, Path]] = []
        for item in sorted(dest.rglob("*")):
            if not item.is_file():
                continue
            parts = item.relative_to(dest).parts
            if "obb" in parts:
                idx = parts.index("obb")
                if idx + 2 <= len(parts) - 1:
                    obbs.append((parts[idx + 1], item))
        return PreparedBundle(
            kind=suffix.lstrip("."),
            apks=candidates,
            obbs=obbs,
            meta=base_info,
            cleanup_dir=dest,
        )
    except BaseException:
        shutil.rmtree(dest, ignore_errors=True)
        raise


# ------------------------------------------------------------------------ download
def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def download_file(
    url: str,
    dest_dir: Path,
    *,
    filename: str | None = None,
    sha256: str | None = None,
    expected_size: int | None = None,
    console: Console | None = None,
    description: str | None = None,
    error_cls: type[SpookDroidError] = InstallError,
) -> Path:
    """Baixa um arquivo com cache, barra de progresso (TTY) e verificação sha256."""
    parsed = urllib.parse.urlparse(url)
    name = filename or urllib.parse.unquote(Path(parsed.path).name) or "download.bin"
    name = safe_filename(name)
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / name

    if dest.exists():
        if sha256 and sha256_file(dest) == sha256.lower():
            if console:
                console.print(f"[dim]usando cache: {dest.name}[/dim]")
            return dest
        if not sha256 and (expected_size is None or dest.stat().st_size == expected_size):
            if console:
                console.print(f"[dim]usando cache: {dest.name}[/dim]")
            return dest

    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    part = dest.with_name(dest.name + ".part")
    try:
        with urllib.request.urlopen(request, timeout=90) as response:
            total = expected_size
            if not total:
                length = response.headers.get("Content-Length")
                total = int(length) if length and length.isdigit() else None
            digest = hashlib.sha256()
            done = 0
            progress: Progress | None = None
            task_id = None
            label = description or name
            if console is not None and console.is_terminal:
                progress = Progress(
                    TextColumn("[bold]{task.description}"),
                    BarColumn(),
                    DownloadColumn(),
                    TransferSpeedColumn(),
                    TimeRemainingColumn(),
                    console=console,
                    transient=True,
                )
                progress.start()
                task_id = progress.add_task(label, total=total)
            try:
                with open(part, "wb") as out:
                    while True:
                        chunk = response.read(256 * 1024)
                        if not chunk:
                            break
                        out.write(chunk)
                        digest.update(chunk)
                        done += len(chunk)
                        if progress is not None and task_id is not None:
                            progress.update(task_id, completed=done)
            finally:
                if progress is not None:
                    progress.stop()
    except (urllib.error.URLError, OSError, ValueError) as exc:
        if isinstance(exc, urllib.error.HTTPError):
            exc.close()
        try:
            part.unlink()
        except OSError:
            pass
        raise error_cls(f"falha ao baixar {url}: {exc}") from exc

    actual_sha = digest.hexdigest()
    if expected_size and done != expected_size:
        part.unlink(missing_ok=True)
        raise error_cls(f"download incompleto de {name}: {done} de {expected_size} bytes")
    if sha256 and actual_sha != sha256.lower():
        part.unlink(missing_ok=True)
        raise error_cls(f"sha256 não confere para {name} (esperado {sha256}, obtido {actual_sha})")
    os.replace(part, dest)
    return dest


def download_apk_url(url: str, cfg: Config, paths: Paths, console: Console | None = None) -> Path:
    """Baixa um APK/bundle a partir de uma URL para o cache do SpookDroid."""
    name = urllib.parse.unquote(Path(urllib.parse.urlparse(url).path).name) or "download.apk"
    if not name.lower().endswith((".apk", ".xapk", ".apks", ".apkm", ".zip")):
        name += ".apk"
    return download_file(url, paths.apk_cache, filename=name, console=console, description=name)


# ------------------------------------------------------------------------ F-Droid
def _localized(value) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        for lang in ("pt-BR", "pt", "en-US", "en-GB", "en"):
            if value.get(lang):
                return str(value[lang])
        for item in value.values():
            if item:
                return str(item)
    return ""


class FdroidIndex:
    """Catálogo oficial do F-Droid (index-v2.json), com cache local e verificação sha256."""

    def __init__(self, paths: Paths, cfg: Config, console: Console | None = None):
        self.paths = paths
        self.cfg = cfg
        self.console = console
        self._data: dict | None = None
        self._apps: dict[str, AppInfo] | None = None

    # ------------------------------------------------------------- índice
    def _stale(self) -> bool:
        file = self.paths.index_file
        if not file.exists():
            return True
        return (time.time() - file.stat().st_mtime) > self.cfg.cache_ttl_hours * 3600

    def _download_index(self) -> None:
        url = self.cfg.fdroid_index_url
        self.paths.cache_dir.mkdir(parents=True, exist_ok=True)
        tmp = self.paths.index_file.with_name(self.paths.index_file.name + ".part")
        request = urllib.request.Request(
            url, headers={"User-Agent": USER_AGENT, "Accept-Encoding": "gzip"}
        )
        try:
            with urllib.request.urlopen(request, timeout=180) as response:
                raw = response.read()
                if (response.headers.get("Content-Encoding") or "").lower() == "gzip":
                    raw = gzip.decompress(raw)
            data = json.loads(raw)
            if not isinstance(data, dict) or "packages" not in data:
                raise ValueError("formato inesperado")
        except Exception as exc:
            if isinstance(exc, urllib.error.HTTPError):
                exc.close()
            if self.paths.index_file.exists():
                if self.console:
                    self.console.print(
                        f"[yellow]aviso:[/yellow] não foi possível atualizar o índice do F-Droid ({exc}); usando o cache local."
                    )
                return
            raise CatalogError(f"não foi possível baixar o índice do F-Droid ({url}): {exc}") from exc
        tmp.write_bytes(raw)
        os.replace(tmp, self.paths.index_file)
        self._data = data
        self._apps = None

    def ensure_index(self, refresh: bool = False) -> None:
        if refresh or self._data is None:
            if refresh or self._stale():
                self._download_index()
        if self._data is None:
            try:
                self._data = json.loads(self.paths.index_file.read_text(encoding="utf-8"))
            except FileNotFoundError as exc:
                raise CatalogError("índice do F-Droid não encontrado") from exc
            except (OSError, json.JSONDecodeError) as exc:
                # cache corrompido: tenta rebaixar
                self._download_index()
                if self._data is None:
                    raise CatalogError(f"índice do F-Droid inválido: {exc}") from exc
        if not isinstance(self._data, dict) or "packages" not in self._data:
            raise CatalogError("índice do F-Droid em formato inesperado")
        if self._apps is None:
            self._build_apps()

    def _build_apps(self) -> None:
        repo_base = self.cfg.fdroid_repo_url.rstrip("/")
        apps: dict[str, AppInfo] = {}
        for pkg, entry in (self._data or {}).get("packages", {}).items():
            try:
                metadata = entry.get("metadata") or {}
                versions = entry.get("versions") or {}
                best = None
                for version in versions.values():
                    file_info = version.get("file") or {}
                    if not file_info.get("name"):
                        continue
                    manifest = version.get("manifest") or {}
                    code = int(manifest.get("versionCode") or 0)
                    added = int(version.get("added") or 0)
                    key = (code, added)
                    if best is None or key > best[0]:
                        best = (key, version, file_info, manifest)
                if best is None:
                    continue
                _key, _version, file_info, manifest = best
                filename = str(file_info.get("name", "")).lstrip("/")
                raw_size = file_info.get("size")
                apps[pkg] = AppInfo(
                    package=pkg,
                    label=_localized(metadata.get("name")) or pkg,
                    version=str(manifest.get("versionName") or ""),
                    version_code=int(manifest.get("versionCode") or 0),
                    summary=_localized(metadata.get("summary")),
                    download_url=f"{repo_base}/{filename}",
                    filename=filename,
                    size=int(raw_size) if isinstance(raw_size, (int, float)) else 0,
                    sha256=str(file_info.get("sha256") or ""),
                    source="fdroid",
                    license=str(metadata.get("license") or ""),
                )
            except Exception:
                continue
        if not apps:
            raise CatalogError("índice do F-Droid sem apps utilizáveis")
        self._apps = apps

    # ------------------------------------------------------------- consultas
    @property
    def apps(self) -> dict[str, AppInfo]:
        self.ensure_index()
        assert self._apps is not None
        return self._apps

    def get(self, package: str) -> AppInfo | None:
        return self.apps.get(package)

    def search(self, query: str, limit: int = 20) -> list[AppInfo]:
        apps = self.apps
        q = query.lower().strip()
        tokens = [t for t in q.split() if t]
        if not tokens:
            return []

        def compact(text: str) -> str:
            return re.sub(r"[^a-z0-9]+", "", text)

        qc = compact(q)
        scored: list[tuple[float, AppInfo]] = []
        for pkg, app in apps.items():
            label = app.label.lower()
            summary = app.summary.lower()
            package = pkg.lower()
            haystack = f"{label} {summary} {package}"
            if not all(t in haystack for t in tokens):
                continue
            label_c = compact(label)
            pkg_c = compact(package)
            score = 0.0
            if package == q:
                score += 130
            if label == q:
                score += 120
            elif label.startswith(q):
                score += 80
            elif q in label:
                score += 60
            # comparação sem pontuação: "fdroid" casa com "F-Droid"
            if qc:
                if label_c == qc:
                    score += 115
                elif qc in label_c:
                    score += 45
                if qc == pkg_c or qc in package.split("."):
                    score += 100
            if q in package:
                score += 30
            if q in summary:
                score += 20
            score += sum(8 for t in tokens if t in label)
            score += sum(3 for t in tokens if t in summary)
            score -= min(len(app.label), 40) * 0.1
            scored.append((score, app))
        scored.sort(key=lambda item: (-item[0], item[1].label.lower()))
        return [app for _score, app in scored[:limit]]

    def resolve(self, target: str) -> AppInfo:
        app = self.get(target)
        if app:
            return app
        results = self.search(target, limit=8)
        if not results:
            raise CatalogError(f"nenhum app encontrado no F-Droid para '{target}'")
        if len(results) == 1:
            return results[0]
        options = "\n".join(f"  {a.package}  — {a.label} ({a.version})" for a in results)
        raise CatalogError(
            f"mais de um app corresponde a '{target}'. Use o nome exato do pacote:\n{options}"
        )

    def fetch(self, app: AppInfo) -> Path:
        if not app.download_url:
            raise CatalogError(f"app sem URL de download: {app.package}")
        if self.console and app.size and not (self.paths.apk_cache / safe_filename(app.filename)).exists():
            self.console.print(
                f"Baixando [bold]{app.label}[/bold] {app.version} ([dim]{human_size(app.size)}[/dim])..."
            )
        return download_file(
            app.download_url,
            self.paths.apk_cache,
            filename=app.filename or f"{app.package}.apk",
            sha256=app.sha256 or None,
            expected_size=app.size or None,
            console=self.console,
            description=app.label,
            error_cls=CatalogError,
        )
