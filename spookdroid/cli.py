"""SpookDroid — emulador Android gerenciável pela linha de comando.

Usa apenas a biblioteca padrão do Python (argparse) e o Android SDK oficial
(Android Emulator QEMU/KVM, adb, aapt2). Apps: Play Store, F-Droid e APKs
locais/URL, inclusive bundles .xapk/.apks/.apkm.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import time
from pathlib import Path

from . import __version__
from .adb import Adb
from .apps import FdroidIndex, aapt2_for, download_apk_url, prepare_apk_source
from .config import (
    Config,
    Paths,
    config_as_dict,
    load_config,
    resolve_paths,
    save_config,
    set_config_value,
)
from .doctor import collect_checks
from .engines import ENGINES, PLAY_STORE_PACKAGE, Engine, build_engine
from .engines.avd import AvdEngine
from .errors import DeviceError, EngineError, InstallError, SpookDroidError
from .models import Device, DeviceState, EngineStatus
from .registry import Registry
from .term import Console, panel, table
from .util import human_size

console = Console()
err_console = Console(stderr=True)

_STATE: dict = {}


# --------------------------------------------------------------------- helpers
def _drop_unknown_devices(cfg: Config, paths: Paths, reg: Registry) -> None:
    stale = [(name, dev.engine) for name, dev in reg.devices.items() if dev.engine not in ENGINES]
    if not stale:
        return
    for name, engine_id in stale:
        del reg.devices[name]
        console.print(
            f"aviso: dispositivo '{name}' removido do registro (motor '{engine_id}' não está mais disponível).",
            color="yellow",
        )
    if cfg.default_device in {name for name, _ in stale}:
        cfg.default_device = None
        save_config(cfg, paths)
    reg.save()


def _load_state() -> tuple[Config, Paths, Registry]:
    if "ctx" not in _STATE:
        paths = resolve_paths()
        cfg = load_config(paths)
        reg = Registry(paths)
        _drop_unknown_devices(cfg, paths, reg)
        _STATE["ctx"] = (cfg, paths, reg)
    return _STATE["ctx"]


def _engine(dev: Device, cfg: Config, paths: Paths) -> Engine:
    try:
        return build_engine(dev.engine, cfg, paths)
    except ValueError as exc:
        raise DeviceError(str(exc)) from exc


def _effective_default(cfg: Config, reg: Registry) -> str | None:
    if cfg.default_device and cfg.default_device in reg.devices:
        return cfg.default_device
    for name, dev in reg.devices.items():
        if not dev.auto:
            return name
    return next(iter(reg.devices), None)


def _resolve_device(name: str | None, cfg: Config, reg: Registry, paths: Paths) -> Device:
    if name:
        return reg.get(name)
    default = _effective_default(cfg, reg)
    if default:
        return reg.get(default)
    # nenhum dispositivo ainda: tenta provisionar o AVD padrão automaticamente
    avd = AvdEngine(cfg, paths)
    if avd.availability().available:
        console.print("Nenhum dispositivo cadastrado; criando 'pixel' com o AVD padrão...", color="dim")
        console.update("Preparando o primeiro AVD...")

        def tick(msg: str) -> None:
            console.update(msg)

        try:
            dev = avd.create_device("pixel", on_status=tick)
        finally:
            console.clear_line()
        reg.add(dev)
        cfg.default_device = "pixel"
        save_config(cfg, paths)
        return dev
    raise DeviceError(
        "nenhum dispositivo disponível: instale o Android SDK e rode 'spookdroid doctor'"
    )


def _ensure_running(
    dev: Device,
    eng: Engine,
    *,
    headless: bool = False,
    timeout: float = 600,
    quiet: bool = False,
) -> EngineStatus:
    st = eng.status(dev)
    if st.state == "running":
        return st
    if not quiet:
        if st.state == "frozen":
            console.print(f"'{dev.name}' está suspenso; acordando...", color="dim")
        elif st.state == "booting":
            console.print(f"'{dev.name}' já está iniciando; aguardando...", color="dim")
        else:
            console.print(f"'{dev.name}' está parado; iniciando...", color="dim")

    def on_status(msg: str) -> None:
        console.update(f"Iniciando {dev.name}: {msg}")

    try:
        st = eng.start(dev, headless=headless, timeout=timeout, on_status=on_status)
    finally:
        console.clear_line()
    if st.state != "running":
        raise EngineError(
            f"'{dev.name}' não ficou pronto (estado: {DeviceState.label(st.state)}). {st.detail}"
        )
    return st


def _resolve_package(query: str, adb: Adb, reg: Registry) -> str:
    packages = adb.list_packages(third_party_only=False)
    if query in packages:
        return query
    third = set(adb.list_packages(third_party_only=True))
    q = query.lower().strip()
    matches: list[str] = []
    for pkg in packages:
        label = str((reg.meta.get(pkg) or {}).get("label") or "").lower()
        if q in pkg.lower() or (label and q in label):
            matches.append(pkg)
    matches.sort(key=lambda p: (0 if p in third else 1, len(p), p))
    if not matches:
        raise DeviceError(f"nenhum app instalado corresponde a '{query}' (veja: spookdroid apps)")
    if len(matches) > 1:
        listing = "\n".join("  " + p for p in matches[:10])
        raise DeviceError(
            f"mais de um app corresponde a '{query}':\n{listing}\nUse o nome exato do pacote."
        )
    return matches[0]


# ---------------------------------------------------------------------- comandos
def cmd_doctor(args: argparse.Namespace) -> None:
    cfg, paths, _reg = _load_state()
    checks = collect_checks(cfg, paths)
    icons = {"ok": "✓ ok", "warn": "! atenção", "fail": "✗ falha"}
    rows = [(c.name, icons.get(c.status, c.status), c.detail) for c in checks]
    table(["Checagem", "Status", "Detalhes"], rows, title="SpookDroid · diagnóstico do ambiente", out=console)
    hints = [c for c in checks if c.hint and c.status != "ok"]
    if hints:
        console.print("\nDicas:")
        for check in hints:
            console.print(f"  • {check.name}: {check.hint}", color="yellow")
    if args.strict and any(c.status == "fail" for c in checks):
        raise SystemExit(1)


def cmd_engines(args: argparse.Namespace) -> None:
    cfg, paths, _reg = _load_state()
    rows = []
    for engine_id, cls in ENGINES.items():
        eng = cls(cfg, paths)
        avail = eng.availability()
        detail = f"{avail.summary} — {avail.detail}" if avail.detail else avail.summary
        rows.append((engine_id, eng.label, "sim" if avail.available else "não", detail))
    table(["ID", "Motor", "Disponível", "Detalhes"], rows, title="Motores disponíveis", out=console)
    console.print(
        "avd = Android Emulator oficial (QEMU/KVM; a imagem google_apis_playstore traz a Play Store)",
        color="dim",
    )


def cmd_devices(args: argparse.Namespace) -> None:
    cfg, paths, reg = _load_state()
    if not reg.devices:
        console.print("Nenhum dispositivo cadastrado. Crie um com: spookdroid create pixel", color="yellow")
        return
    default = _effective_default(cfg, reg)
    rows = []
    for name, dev in reg.devices.items():
        eng = _engine(dev, cfg, paths)
        st = eng.status(dev)
        rows.append(
            (
                "●" if name == default else "",
                name,
                dev.engine,
                DeviceState.label(st.state),
                st.serial or "—",
                st.android or "—",
                st.detail,
            )
        )
    table(
        ["", "Nome", "Motor", "Estado", "ADB", "Android", "Detalhes"],
        rows,
        title="Dispositivos",
        out=console,
    )
    console.print("● = dispositivo padrão. Use -d/--device <nome> para escolher outro.", color="dim")


def cmd_create(args: argparse.Namespace) -> None:
    cfg, paths, reg = _load_state()
    if args.name in reg.devices:
        raise DeviceError(f"já existe um dispositivo chamado '{args.name}'")
    avd = AvdEngine(cfg, paths)
    console.update("Preparando o AVD...")

    def tick(msg: str) -> None:
        console.update(msg)

    try:
        dev = avd.create_device(
            args.name,
            image=args.image,
            hw_device=args.profile,
            ram_mb=args.ram,
            cores=args.cores,
            gpu=args.gpu,
            data_size=args.data_size,
            install=not args.no_install,
            on_status=tick,
        )
    finally:
        console.clear_line()
    reg.add(dev)
    if args.default or cfg.default_device is None:
        cfg.default_device = args.name
        save_config(cfg, paths)
    p = dev.profile
    console.print(f"✓ Dispositivo '{args.name}' criado (AVD {p['avd_name']}).", color="green")
    console.print(
        f"  Android {p['api']} · {p['variant']} · {p['abi']} · perfil {p['device']} · "
        f"{p['ram_mb']} MB RAM · {p['cores']} CPUs · GPU {p['gpu']} · dados {p['data_size']}"
    )
    console.print(f"Próximos passos: spookdroid start {args.name}  →  spookdroid store {args.name}", color="dim")


def cmd_start(args: argparse.Namespace) -> None:
    cfg, paths, reg = _load_state()
    dev = _resolve_device(args.device, cfg, reg, paths)
    eng = _engine(dev, cfg, paths)
    st = eng.status(dev)
    if st.state == "running":
        extra = f", Android {st.android}" if st.android else ""
        console.print(f"● '{dev.name}' já está rodando ({st.serial or '?'}{extra}).", color="green")
        return
    if st.state == "frozen":
        console.print(f"'{dev.name}' está suspenso; acordando...", color="dim")
    elif st.state == "booting":
        console.print(f"'{dev.name}' já está iniciando; aguardando...", color="dim")
    else:
        console.print(f"Iniciando '{dev.name}' ({eng.label})...")

    def on_status(msg: str) -> None:
        console.update(f"Iniciando {dev.name}: {msg}")

    try:
        st = eng.start(dev, headless=args.headless, timeout=args.timeout, on_status=on_status)
    finally:
        console.clear_line()
    extra = f", Android {st.android}" if st.android else ""
    console.print(
        f"● '{dev.name}' pronto ({DeviceState.label(st.state)}, {st.serial or '?'}{extra}).",
        color="green",
    )
    console.print(
        f"Próximos passos: spookdroid store {dev.name}  ·  spookdroid apps  ·  spookdroid ui {dev.name}",
        color="dim",
    )


def cmd_stop(args: argparse.Namespace) -> None:
    cfg, paths, reg = _load_state()
    dev = _resolve_device(args.device, cfg, reg, paths)
    eng = _engine(dev, cfg, paths)
    msg = eng.stop(dev)
    console.print(f"✓ {msg}", color="green")


def cmd_status(args: argparse.Namespace) -> None:
    cfg, paths, reg = _load_state()
    dev = _resolve_device(args.device, cfg, reg, paths)
    eng = _engine(dev, cfg, paths)
    st = eng.status(dev)
    default = _effective_default(cfg, reg)
    rows: list[tuple[str, str]] = [
        ("Dispositivo", dev.name + (" (padrão)" if dev.name == default else "")),
        ("Motor", f"{eng.label} ({dev.engine})"),
        ("Estado", DeviceState.label(st.state) + (f" — {st.detail}" if st.detail else "")),
        ("ADB", st.serial or "—"),
    ]
    if st.state == "running" and st.serial:
        adb = eng.adb(dev)
        android = st.android or adb.android_version() or "?"
        sdk_int = adb.sdk_int()
        rows.append(("Android", f"{android}" + (f" (API {sdk_int})" if sdk_int else "")))
        try:
            ps = "instalada" if adb.is_installed(PLAY_STORE_PACKAGE) else "não instalada"
            rows.append(("Play Store", ps))
            rows.append(("Apps de terceiros", str(len(adb.list_packages(third_party_only=True)))))
        except SpookDroidError:
            pass
    if dev.profile.get("avd_name"):
        rows.append(("AVD", f"{dev.profile['avd_name']} · imagem {dev.profile.get('image', '?')}"))
    elif dev.profile.get("image"):
        rows.append(("Imagem", str(dev.profile["image"])))
    panel(f"SpookDroid · {dev.name}", rows, out=console)


def cmd_ui(args: argparse.Namespace) -> None:
    cfg, paths, reg = _load_state()
    dev = _resolve_device(args.device, cfg, reg, paths)
    eng = _engine(dev, cfg, paths)
    st = eng.status(dev)
    if st.state != "running":
        _ensure_running(dev, eng, headless=False, timeout=args.timeout)
    msg = eng.show_ui(dev)
    console.print(f"✓ {msg}", color="green")


def cmd_store(args: argparse.Namespace) -> None:
    cfg, paths, reg = _load_state()
    dev = _resolve_device(args.device, cfg, reg, paths)
    eng = _engine(dev, cfg, paths)
    _ensure_running(dev, eng)
    msg = eng.open_store(dev, args.search)
    console.print(f"✓ {msg}", color="green")
    console.print(
        "Na primeira vez, faça login com sua conta Google na própria Play Store (janela do Android). "
        "A partir daí é só instalar apps normalmente por ela.",
        color="dim",
    )


def cmd_install(args: argparse.Namespace) -> None:
    cfg, paths, reg = _load_state()
    dev = _resolve_device(args.device, cfg, reg, paths)
    eng = _engine(dev, cfg, paths)
    _ensure_running(dev, eng)
    aapt2 = aapt2_for(cfg)
    for target in args.targets:
        if target.startswith(("http://", "https://")):
            console.print(f"Baixando {target}...")
            src = download_apk_url(target, cfg, paths, console)
        else:
            src = Path(target).expanduser()
            if not src.is_file():
                raise InstallError(f"arquivo não encontrado: {target}")
        bundle = prepare_apk_source(src, paths.tmp_dir, aapt2)
        try:
            meta = bundle.meta
            details: list[str] = []
            if meta.version:
                details.append(f"v{meta.version}")
            if meta.package:
                details.append(meta.package)
            if len(bundle.apks) > 1:
                details.append(f"{len(bundle.apks)} splits")
            if bundle.obbs:
                details.append(f"{len(bundle.obbs)} OBB(s)")
            info = " · ".join(details) or bundle.kind
            console.print(f"Instalando {meta.label} ({info}) em '{dev.name}'...")
            eng.install(dev, bundle.apks, bundle.obbs, reinstall=args.reinstall, grant=args.grant)
            if meta.package:
                reg.set_meta(
                    meta.package,
                    label=meta.label,
                    version=meta.version,
                    source="apk" if bundle.kind == "apk" else bundle.kind,
                    file=src.name,
                )
            hint = f" — abra com: spookdroid launch {meta.package}" if meta.package else ""
            console.print(f"✓ {meta.label} instalado{hint}", color="green")
        finally:
            bundle.cleanup()


def cmd_uninstall(args: argparse.Namespace) -> None:
    cfg, paths, reg = _load_state()
    dev = _resolve_device(args.device, cfg, reg, paths)
    eng = _engine(dev, cfg, paths)
    eng.adb(dev).uninstall(args.package)
    if args.package in reg.meta:
        del reg.meta[args.package]
        reg.save()
    console.print(f"✓ '{args.package}' desinstalado de '{dev.name}'.", color="green")


def cmd_apps(args: argparse.Namespace) -> None:
    cfg, paths, reg = _load_state()
    dev = _resolve_device(args.device, cfg, reg, paths)
    eng = _engine(dev, cfg, paths)
    adb = eng.adb(dev)
    third = set(adb.list_packages(third_party_only=True))
    packages = adb.list_packages(third_party_only=not args.all_apps)
    needle = (args.filter_ or "").lower().strip()
    rows: list[tuple[str, str, str]] = []
    for pkg in packages:
        meta = reg.meta.get(pkg) or {}
        label = str(meta.get("label") or "")
        origin = str(meta.get("source") or "")
        if needle and needle not in pkg.lower() and needle not in label.lower():
            continue
        origin_cell = origin if origin else ("sistema" if pkg not in third else "—")
        rows.append((pkg, label or "—", origin_cell))
    title = f"Apps em '{dev.name}'" + ("" if args.all_apps else " (de terceiros)")
    shown = rows[:400]
    table(["Pacote", "Nome", "Origem"], shown, title=title, out=console)
    summary = f"{len(rows)} app(s)" + (f" — filtro: '{args.filter_}'" if args.filter_ else "")
    if len(rows) > len(shown):
        summary += f" (mostrando os {len(shown)} primeiros)"
    console.print(summary, color="dim")


def cmd_launch(args: argparse.Namespace) -> None:
    cfg, paths, reg = _load_state()
    dev = _resolve_device(args.device, cfg, reg, paths)
    eng = _engine(dev, cfg, paths)
    _ensure_running(dev, eng)
    adb = eng.adb(dev)
    package = _resolve_package(args.target, adb, reg)
    msg = eng.launch(dev, package)
    console.print(f"✓ {msg}", color="green")


def cmd_stop_app(args: argparse.Namespace) -> None:
    cfg, paths, reg = _load_state()
    dev = _resolve_device(args.device, cfg, reg, paths)
    eng = _engine(dev, cfg, paths)
    msg = eng.adb(dev).force_stop(args.package)
    console.print(f"✓ {msg}", color="green")


def cmd_search(args: argparse.Namespace) -> None:
    cfg, paths, _reg = _load_state()
    index = FdroidIndex(paths, cfg, console)
    console.update("Carregando o catálogo do F-Droid...")
    try:
        index.ensure_index(refresh=args.refresh)
        results = index.search(args.query, limit=args.limit)
    finally:
        console.clear_line()
    if not results:
        console.print(f"Nenhum app encontrado no F-Droid para '{args.query}'.", color="yellow")
        return
    rows = [
        (
            info.package,
            info.label,
            info.version or "—",
            human_size(info.size) if info.size else "—",
            info.summary or "",
        )
        for info in results
    ]
    table(
        ["Pacote", "Nome", "Versão", "Tam.", "Resumo"],
        rows,
        title=f"F-Droid · busca por '{args.query}'",
        max_widths=[None, None, None, None, 70],
        out=console,
    )
    console.print("Instale com: spookdroid get <pacote>", color="dim")


def cmd_get(args: argparse.Namespace) -> None:
    cfg, paths, reg = _load_state()
    dev = _resolve_device(args.device, cfg, reg, paths)
    eng = _engine(dev, cfg, paths)
    index = FdroidIndex(paths, cfg, console)
    console.update("Consultando o catálogo do F-Droid...")
    try:
        index.ensure_index(refresh=args.refresh)
        info = index.resolve(args.target)
    finally:
        console.clear_line()
    panel(
        "F-Droid",
        [
            f"{info.label}  v{info.version} · {info.package}",
            info.summary,
            f"F-Droid · {human_size(info.size)} · licença {info.license or '?'} · sha256 {info.sha256[:16]}…",
        ],
        out=console,
    )
    apk_path = index.fetch(info)
    _ensure_running(dev, eng)
    bundle = prepare_apk_source(apk_path, paths.tmp_dir, aapt2_for(cfg))
    try:
        console.print(f"Instalando {info.label} em '{dev.name}'...")
        eng.install(dev, bundle.apks, bundle.obbs)
    finally:
        bundle.cleanup()
    reg.set_meta(info.package, label=info.label, version=info.version, source="fdroid", file=apk_path.name)
    console.print(f"✓ {info.label} instalado em '{dev.name}'.", color="green")
    if args.launch_app:
        console.print(f"✓ {eng.launch(dev, info.package)}", color="green")
    else:
        console.print(f"Abra com: spookdroid launch {info.package}", color="dim")


def cmd_screenshot(args: argparse.Namespace) -> None:
    cfg, paths, reg = _load_state()
    dev = _resolve_device(args.device, cfg, reg, paths)
    eng = _engine(dev, cfg, paths)
    adb = eng.adb(dev)
    if args.output:
        out = args.output.expanduser()
    else:
        out = Path.cwd() / f"spookdroid-{dev.name}-{time.strftime('%Y%m%d-%H%M%S')}.png"
    if out.suffix.lower() != ".png":
        out = out.with_suffix(".png")
    adb.screencap(out)
    console.print(f"✓ Screenshot salvo em {out.resolve()}", color="green")


def cmd_shell(args: argparse.Namespace) -> None:
    cfg, paths, reg = _load_state()
    dev = _resolve_device(args.device, cfg, reg, paths)
    eng = _engine(dev, cfg, paths)
    adb = eng.adb(dev)
    cmd_args = list(args.cmd)
    if cmd_args and cmd_args[0] == "--":
        cmd_args = cmd_args[1:]
    if not cmd_args:
        console.print(f"adb shell interativo em '{dev.name}' (saia com Ctrl+D ou 'exit')", color="dim")
        cp = subprocess.run([adb.adb, "-s", adb.serial, "shell"])
        raise SystemExit(cp.returncode)
    cp = adb.shell_cp(cmd_args, timeout=None)
    if cp.stdout:
        sys.stdout.write(cp.stdout)
        sys.stdout.flush()
    if cp.stderr:
        sys.stderr.write(cp.stderr)
        sys.stderr.flush()
    raise SystemExit(cp.returncode)


def cmd_push(args: argparse.Namespace) -> None:
    cfg, paths, reg = _load_state()
    dev = _resolve_device(args.device, cfg, reg, paths)
    eng = _engine(dev, cfg, paths)
    src = args.source.expanduser()
    if not src.exists():
        raise InstallError(f"arquivo/diretório não encontrado: {args.source}")
    out = eng.adb(dev).push(src, args.remote)
    console.print(f"✓ {out or 'arquivo enviado'}", color="green")


def cmd_pull(args: argparse.Namespace) -> None:
    cfg, paths, reg = _load_state()
    dev = _resolve_device(args.device, cfg, reg, paths)
    eng = _engine(dev, cfg, paths)
    if args.local:
        dest = args.local.expanduser()
    else:
        dest = Path.cwd() / (Path(args.remote.rstrip("/")).name or "arquivo")
    out = eng.adb(dev).pull(args.remote, dest)
    console.print(f"✓ {out or f'arquivo salvo em {dest}'}", color="green")


def cmd_config_show(args: argparse.Namespace) -> None:
    cfg, paths, _reg = _load_state()
    rows = [(key, str(value) if value is not None else "(automático)") for key, value in config_as_dict(cfg).items()]
    table(["Chave", "Valor"], rows, title="Configuração", out=console)
    console.print(f"config: {paths.config_file}", color="dim")
    console.print(f"dados:  {paths.data_dir}", color="dim")


def cmd_config_set(args: argparse.Namespace) -> None:
    cfg, paths, _reg = _load_state()
    try:
        set_config_value(cfg, args.key, args.value, paths)
    except KeyError as exc:
        raise DeviceError(f"chave de configuração desconhecida: '{args.key}'") from exc
    except ValueError as exc:
        raise DeviceError(f"valor inválido para '{args.key}': {args.value!r}") from exc
    console.print(f"✓ {args.key} = {getattr(cfg, args.key)!r}", color="green")


# ---------------------------------------------------------------------- parser
def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="spookdroid",
        description=(
            "Emulador Android gerenciável pela linha de comando (Android SDK oficial, sem dependências externas).\n"
            "Apps: Play Store, F-Droid e APKs locais/URL (inclusive .xapk/.apks/.apkm)."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("-V", "--version", action="version", version=f"spookdroid {__version__}")
    sub = parser.add_subparsers(dest="command", metavar="comando")

    p = sub.add_parser("doctor", help="Verifica KVM, adb, SDK, emulador, imagem Play Store, disco e catálogo.")
    p.add_argument("--strict", action="store_true", help="Sai com código 1 se alguma checagem falhar.")
    p.set_defaults(handler=cmd_doctor)

    p = sub.add_parser("engines", help="Lista os motores de emulação e se estão prontos.")
    p.set_defaults(handler=cmd_engines)

    p = sub.add_parser("devices", help="Lista os dispositivos cadastrados e o estado atual.")
    p.set_defaults(handler=cmd_devices)

    p = sub.add_parser("create", help="Cria um AVD (Android Virtual Device).")
    p.add_argument("name", help="Nome do dispositivo (ex.: pixel, trabalho).")
    p.add_argument("--image", help="ID da system image (ex.: system-images;android-36;google_apis_playstore;x86_64).")
    p.add_argument("--profile", help="Perfil de hardware do AVD (avdmanager -d): pixel_7, pixel_5, medium_phone...")
    p.add_argument("--ram", type=int, help="RAM do AVD em MB.")
    p.add_argument("--cores", type=int, help="Núcleos de CPU do AVD.")
    p.add_argument("--gpu", help="GPU do AVD: auto, host, swiftshader_indirect.")
    p.add_argument("--data-size", help="Tamanho da partição de dados (ex.: 8G).")
    p.add_argument("--default", action="store_true", help="Definir como dispositivo padrão.")
    p.add_argument("--no-install", action="store_true", help="Não baixar pacotes ausentes do SDK automaticamente.")
    p.set_defaults(handler=cmd_create)

    p = sub.add_parser("start", help="Liga o dispositivo e espera o Android ficar pronto.")
    p.add_argument("device", nargs="?", help="Dispositivo (padrão: o dispositivo padrão).")
    p.add_argument("--headless", action="store_true", help="Iniciar sem janela (automação/testes).")
    p.add_argument("-t", "--timeout", type=int, default=600, help="Segundos máximos aguardando o boot.")
    p.set_defaults(handler=cmd_start)

    p = sub.add_parser("stop", help="Desliga o dispositivo (o snapshot é salvo).")
    p.add_argument("device", nargs="?", help="Dispositivo (padrão: o dispositivo padrão).")
    p.set_defaults(handler=cmd_stop)

    p = sub.add_parser("status", help="Mostra o estado detalhado do dispositivo.")
    p.add_argument("device", nargs="?", help="Dispositivo (padrão: o dispositivo padrão).")
    p.set_defaults(handler=cmd_status)

    p = sub.add_parser("ui", help="Mostra a janela do Android (inicia com janela se preciso).")
    p.add_argument("device", nargs="?", help="Dispositivo (padrão: o dispositivo padrão).")
    p.add_argument("-t", "--timeout", type=int, default=600, help="Segundos máximos aguardando o boot, se precisar iniciar.")
    p.set_defaults(handler=cmd_ui)

    p = sub.add_parser("store", help="Abre a Google Play Store no Android (opcionalmente com uma busca).")
    p.add_argument("device", nargs="?", help="Dispositivo (padrão: o dispositivo padrão).")
    p.add_argument("-s", "--search", help="Abre a Play Store já buscando por este termo.")
    p.set_defaults(handler=cmd_store)

    p = sub.add_parser("install", help="Instala APKs (arquivo local, URL ou bundle com splits/OBB).")
    p.add_argument("targets", nargs="+", help="Arquivo(s) .apk/.xapk/.apks/.apkm ou URL(s) http(s).")
    p.add_argument("-d", "--device", help="Dispositivo alvo.")
    p.add_argument("--reinstall", action=argparse.BooleanOptionalAction, default=True, help="Substituir app já instalado (-r).")
    p.add_argument("--grant", action=argparse.BooleanOptionalAction, default=True, help="Conceder permissões runtime automaticamente (-g).")
    p.set_defaults(handler=cmd_install)

    p = sub.add_parser("uninstall", help="Desinstala um app pelo nome do pacote.")
    p.add_argument("package", help="Pacote do app (ex.: org.fdroid.fdroid).")
    p.add_argument("-d", "--device", help="Dispositivo alvo.")
    p.set_defaults(handler=cmd_uninstall)

    p = sub.add_parser("apps", help="Lista os apps instalados no dispositivo.")
    p.add_argument("device", nargs="?", help="Dispositivo (padrão: o dispositivo padrão).")
    p.add_argument("-a", "--all", dest="all_apps", action="store_true", help="Incluir apps de sistema.")
    p.add_argument("-f", "--filter", dest="filter_", help="Filtrar por texto no pacote ou nome.")
    p.set_defaults(handler=cmd_apps)

    p = sub.add_parser("launch", help="Abre um app instalado no Android.")
    p.add_argument("target", help="Pacote exato ou parte do nome/rótulo do app (ex.: fdroid).")
    p.add_argument("-d", "--device", help="Dispositivo alvo.")
    p.set_defaults(handler=cmd_launch)

    p = sub.add_parser("stop-app", help="Força o encerramento de um app.")
    p.add_argument("package", help="Pacote do app.")
    p.add_argument("-d", "--device", help="Dispositivo alvo.")
    p.set_defaults(handler=cmd_stop_app)

    p = sub.add_parser("search", help="Busca apps no catálogo oficial do F-Droid.")
    p.add_argument("query", help="Termo de busca (nome, pacote ou descrição).")
    p.add_argument("-n", "--limit", type=int, default=15, help="Máximo de resultados.")
    p.add_argument("--refresh", action="store_true", help="Baixar o índice do F-Droid novamente.")
    p.set_defaults(handler=cmd_search)

    p = sub.add_parser("get", help="Baixa um app do F-Droid (verificando sha256) e instala no dispositivo.")
    p.add_argument("target", help="Pacote exato ou nome do app no F-Droid (ex.: org.fdroid.fdroid).")
    p.add_argument("-d", "--device", help="Dispositivo alvo.")
    p.add_argument("--refresh", action="store_true", help="Baixar o índice do F-Droid novamente.")
    p.add_argument("-l", "--launch", dest="launch_app", action="store_true", help="Abrir o app depois de instalar.")
    p.set_defaults(handler=cmd_get)

    p = sub.add_parser("screenshot", help="Salva um screenshot da tela do Android.")
    p.add_argument("device", nargs="?", help="Dispositivo (padrão: o dispositivo padrão).")
    p.add_argument("-o", "--output", type=Path, help="Arquivo de saída (.png).")
    p.set_defaults(handler=cmd_screenshot)

    p = sub.add_parser(
        "shell",
        help="Executa um comando no Android via adb shell, ou abre um shell interativo.",
        description=(
            "Executa um comando no Android via adb shell, ou abre um shell interativo.\n"
            "Exemplos: spookdroid shell -d pixel getprop ro.build.version.release\n"
            "          spookdroid shell -d pixel -- \"pm list packages | grep google\""
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("-d", "--device", help="Dispositivo alvo.")
    p.add_argument("cmd", nargs=argparse.REMAINDER, help="Comando a executar (opcional).")
    p.set_defaults(handler=cmd_shell)

    p = sub.add_parser("push", help="Copia um arquivo/diretório do computador para o Android (adb push).")
    p.add_argument("source", type=Path, help="Arquivo ou diretório local.")
    p.add_argument("remote", help="Destino no Android (ex.: /sdcard/Download/).")
    p.add_argument("-d", "--device", help="Dispositivo alvo.")
    p.set_defaults(handler=cmd_push)

    p = sub.add_parser("pull", help="Copia um arquivo do Android para o computador (adb pull).")
    p.add_argument("remote", help="Arquivo no Android (ex.: /sdcard/Download/foo.pdf).")
    p.add_argument("local", nargs="?", type=Path, help="Destino local (padrão: diretório atual).")
    p.add_argument("-d", "--device", help="Dispositivo alvo.")
    p.set_defaults(handler=cmd_pull)

    p_config = sub.add_parser("config", help="Mostra ou altera a configuração do SpookDroid.")
    p_config.set_defaults(_parser=p_config)
    cfg_sub = p_config.add_subparsers(dest="config_command", metavar="subcomando")

    pc = cfg_sub.add_parser("show", help="Mostra a configuração atual e os caminhos usados.")
    pc.set_defaults(handler=cmd_config_show)

    pc = cfg_sub.add_parser("set", help="Altera uma chave de configuração.")
    pc.add_argument("key", help="Chave de configuração (veja 'spookdroid config show').")
    pc.add_argument("value", help="Novo valor ('none' limpa campos opcionais).")
    pc.set_defaults(handler=cmd_config_set)

    return parser


def main(argv: list[str] | None = None) -> None:
    parser = _build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "command", None):
        parser.print_help()
        return
    if args.command == "config" and not getattr(args, "config_command", None):
        args._parser.print_help()
        return
    try:
        args.handler(args)
    except SpookDroidError as exc:
        err_console.print(f"erro: {exc}", color="red")
        raise SystemExit(1) from None
    except KeyboardInterrupt:
        err_console.print("\ninterrompido", color="dim")
        raise SystemExit(130) from None


if __name__ == "__main__":
    main()
