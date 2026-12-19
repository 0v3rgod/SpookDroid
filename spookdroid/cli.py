"""SpookDroid — emulador Android gerenciável pela linha de comando.

Motores: avd (Android Emulator oficial, QEMU/KVM, imagens com Play Store) e
waydroid (Android em container). Apps: Play Store, F-Droid e APKs locais/URL.
"""

from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path
from typing import Annotated, Optional

import typer
from rich.console import Console
from rich.markup import escape as esc
from rich.panel import Panel
from rich.table import Table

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
from .engines.waydroid import WaydroidEngine
from .errors import DeviceError, EngineError, InstallError, SpookDroidError
from .models import Device, DeviceState, EngineStatus
from .registry import Registry
from .util import human_size

console = Console(highlight=False)
err_console = Console(stderr=True, highlight=False)

app = typer.Typer(
    add_completion=False,
    no_args_is_help=True,
    rich_markup_mode="rich",
    help=(
        "Emulador Android gerenciável pela linha de comando.\n\n"
        "Motores: [bold]avd[/bold] (Android Emulator oficial, QEMU/KVM, com Play Store) e "
        "[bold]waydroid[/bold] (Android em container). "
        "Apps: Play Store, F-Droid e APKs locais/URL (inclusive .xapk/.apks/.apkm)."
    ),
)

STATE_STYLE = {
    "running": "bold green",
    "frozen": "yellow",
    "booting": "cyan",
    "stopped": "dim",
    "unavailable": "red",
}

_STATE: dict = {}


# --------------------------------------------------------------------- helpers
def _load_state() -> tuple[Config, Paths, Registry]:
    if "ctx" not in _STATE:
        paths = resolve_paths()
        cfg = load_config(paths)
        reg = Registry(paths)
        _bootstrap(cfg, paths, reg)
        _STATE["ctx"] = (cfg, paths, reg)
    return _STATE["ctx"]


def _bootstrap(cfg: Config, paths: Paths, reg: Registry) -> None:
    """Registra o Waydroid automaticamente se ele estiver instalado."""
    if "waydroid" in reg.devices:
        return
    if any(dev.engine == "waydroid" for dev in reg.devices.values()):
        return
    wd = WaydroidEngine(cfg, paths)
    if wd.availability().available:
        reg.add(
            Device(
                name="waydroid",
                engine="waydroid",
                profile={"image": "Waydroid (container Android)"},
                auto=True,
            )
        )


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
        console.print("[dim]Nenhum dispositivo cadastrado; criando 'pixel' com o AVD padrão...[/dim]")
        with console.status("Preparando o primeiro AVD...", spinner="dots") as status:
            dev = avd.create_device("pixel", on_status=lambda m: status.update(f"[bold]{esc(m)}[/bold]"))
        reg.add(dev)
        cfg.default_device = "pixel"
        save_config(cfg, paths)
        return dev
    raise DeviceError(
        "nenhum dispositivo disponível: instale o Android SDK (motor avd) ou o Waydroid e rode 'spookdroid doctor'"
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
            console.print(f"[dim]'{dev.name}' está suspenso; acordando...[/dim]")
        elif st.state == "booting":
            console.print(f"[dim]'{dev.name}' já está iniciando; aguardando...[/dim]")
        else:
            console.print(f"[dim]'{dev.name}' está parado; iniciando...[/dim]")
    with console.status(f"Iniciando {dev.name}...", spinner="dots") as status:
        st = eng.start(
            dev,
            headless=headless,
            timeout=timeout,
            on_status=lambda m: status.update(f"[bold]{esc(m)}[/bold]"),
        )
    if st.state != "running":
        raise EngineError(
            f"'{dev.name}' não ficou pronto (estado: {DeviceState.label(st.state)}). {st.detail}"
        )
    return st


def _state_markup(state: str) -> str:
    return f"[{STATE_STYLE.get(state, 'white')}]{DeviceState.label(state)}[/]"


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
@app.callback()
def _callback(
    version: Annotated[
        bool,
        typer.Option("--version", "-V", help="Mostra a versão e sai.", is_eager=True),
    ] = False,
) -> None:
    if version:
        console.print(f"spookdroid {__version__}")
        raise typer.Exit()


@app.command()
def doctor(
    strict: Annotated[bool, typer.Option("--strict", help="Sai com código 1 se alguma checagem falhar.")] = False,
) -> None:
    """Verifica KVM, ADB, Android SDK, emulador, imagem Play Store, Waydroid e disco."""
    cfg, paths, _reg = _load_state()
    checks = collect_checks(cfg, paths)
    table = Table(title="SpookDroid · diagnóstico do ambiente", title_justify="left", header_style="bold")
    table.add_column("Checagem")
    table.add_column("Status")
    table.add_column("Detalhes")
    icons = {
        "ok": "[green]✓ ok[/green]",
        "warn": "[yellow]! atenção[/yellow]",
        "fail": "[red]✗ falha[/red]",
    }
    for check in checks:
        table.add_row(esc(check.name), icons.get(check.status, check.status), esc(check.detail))
    console.print(table)
    hints = [c for c in checks if c.hint and c.status != "ok"]
    if hints:
        console.print("\n[bold]Dicas:[/bold]")
        for check in hints:
            console.print(f"  [yellow]•[/yellow] [bold]{esc(check.name)}[/bold]: {esc(check.hint)}")
    if strict and any(c.status == "fail" for c in checks):
        raise typer.Exit(code=1)


@app.command()
def engines() -> None:
    """Lista os motores de emulação (AVD/QEMU e Waydroid) e se estão prontos."""
    cfg, paths, _reg = _load_state()
    table = Table(title="Motores disponíveis", title_justify="left", header_style="bold")
    table.add_column("ID")
    table.add_column("Motor")
    table.add_column("Disponível")
    table.add_column("Detalhes")
    for engine_id, cls in ENGINES.items():
        eng = cls(cfg, paths)
        avail = eng.availability()
        table.add_row(
            engine_id,
            esc(eng.label),
            "[green]sim[/green]" if avail.available else "[red]não[/red]",
            esc(f"{avail.summary} — {avail.detail}" if avail.detail else avail.summary),
        )
    console.print(table)
    console.print(
        "[dim]avd = Android Emulator oficial (QEMU/KVM; a imagem google_apis_playstore traz a Play Store) · "
        "waydroid = Android em container (leve, usa o kernel do host)[/dim]"
    )


@app.command()
def devices() -> None:
    """Lista os dispositivos cadastrados e o estado atual de cada um."""
    cfg, paths, reg = _load_state()
    table = Table(title="Dispositivos", title_justify="left", header_style="bold")
    for col in ("", "Nome", "Motor", "Estado", "ADB", "Android", "Detalhes"):
        table.add_column(col)
    if not reg.devices:
        console.print("[yellow]Nenhum dispositivo cadastrado.[/yellow] Crie um com: spookdroid create pixel")
    default = _effective_default(cfg, reg)
    for name, dev in reg.devices.items():
        eng = _engine(dev, cfg, paths)
        st = eng.status(dev)
        mark = "[green]●[/green]" if name == default else ""
        table.add_row(
            mark,
            esc(name),
            dev.engine,
            _state_markup(st.state),
            esc(st.serial or "—"),
            esc(st.android or "—"),
            esc(st.detail),
        )
    console.print(table)
    console.print("[dim]● = dispositivo padrão. Use -d/--device <nome> para escolher outro.[/dim]")


@app.command()
def create(
    name: Annotated[str, typer.Argument(help="Nome do dispositivo (ex.: pixel, trabalho).")],
    engine: Annotated[
        str,
        typer.Option("--engine", "-e", help="Motor: avd (padrão, QEMU/KVM com Play Store) ou waydroid (container)."),
    ] = "avd",
    image: Annotated[
        Optional[str],
        typer.Option("--image", help="ID da system image (ex.: system-images;android-36;google_apis_playstore;x86_64)."),
    ] = None,
    profile: Annotated[
        Optional[str],
        typer.Option("--profile", help="Perfil de hardware do AVD (avdmanager -d): pixel_7, pixel_5, medium_phone..."),
    ] = None,
    ram: Annotated[Optional[int], typer.Option("--ram", help="RAM do AVD em MB.")] = None,
    cores: Annotated[Optional[int], typer.Option("--cores", help="Núcleos de CPU do AVD.")] = None,
    gpu: Annotated[Optional[str], typer.Option("--gpu", help="GPU do AVD: auto, host, swiftshader_indirect.")] = None,
    data_size: Annotated[Optional[str], typer.Option("--data-size", help="Tamanho da partição de dados (ex.: 8G).")] = None,
    default: Annotated[bool, typer.Option("--default", help="Definir como dispositivo padrão.")] = False,
    no_install: Annotated[bool, typer.Option("--no-install", help="Não baixar pacotes ausentes do SDK automaticamente.")] = False,
) -> None:
    """Cria um dispositivo: AVD (Android Emulator) ou alias para o Waydroid."""
    cfg, paths, reg = _load_state()
    if engine not in ENGINES:
        raise DeviceError(f"motor desconhecido: '{engine}' (use: {', '.join(ENGINES)})")
    if name in reg.devices:
        raise DeviceError(f"já existe um dispositivo chamado '{name}'")

    if engine == "waydroid":
        wd = WaydroidEngine(cfg, paths)
        avail = wd.availability()
        if not avail.available:
            raise EngineError("Waydroid não está instalado/utilizável: " + avail.detail)
        existing = [d.name for d in reg.devices.values() if d.engine == "waydroid"]
        if existing:
            raise DeviceError(f"o Waydroid só tem uma instância; já existe o dispositivo '{existing[0]}'")
        reg.add(Device(name=name, engine="waydroid", profile={"image": "Waydroid (container Android)"}))
        console.print(f"[green]✓[/green] Dispositivo '{esc(name)}' criado (motor Waydroid).")
        if default or cfg.default_device is None:
            cfg.default_device = name
            save_config(cfg, paths)
            console.print(f"[dim]Dispositivo padrão: {name}[/dim]")
        return

    avd = AvdEngine(cfg, paths)
    with console.status("Preparando o AVD...", spinner="dots") as status:
        dev = avd.create_device(
            name,
            image=image,
            hw_device=profile,
            ram_mb=ram,
            cores=cores,
            gpu=gpu,
            data_size=data_size,
            install=not no_install,
            on_status=lambda m: status.update(f"[bold]{esc(m)}[/bold]"),
        )
    reg.add(dev)
    if default or cfg.default_device is None:
        cfg.default_device = name
        save_config(cfg, paths)
    p = dev.profile
    console.print(f"[green]✓[/green] Dispositivo '{esc(name)}' criado (AVD [bold]{esc(p['avd_name'])}[/bold]).")
    console.print(
        f"  Android {p['api']} · {esc(p['variant'])} · {esc(p['abi'])} · perfil {esc(p['device'])} · "
        f"{p['ram_mb']} MB RAM · {p['cores']} CPUs · GPU {esc(p['gpu'])} · dados {esc(p['data_size'])}"
    )
    console.print(f"[dim]Próximos passos: spookdroid start {esc(name)}  →  spookdroid store {esc(name)}[/dim]")


@app.command()
def start(
    device: Annotated[Optional[str], typer.Argument(help="Dispositivo (padrão: o dispositivo padrão).")] = None,
    headless: Annotated[bool, typer.Option("--headless", help="AVD: iniciar sem janela (automação/testes).")] = False,
    timeout: Annotated[int, typer.Option("--timeout", "-t", help="Segundos máximos aguardando o boot.")] = 600,
) -> None:
    """Liga o dispositivo (ou acorda o Waydroid) e espera o Android ficar pronto."""
    cfg, paths, reg = _load_state()
    dev = _resolve_device(device, cfg, reg, paths)
    eng = _engine(dev, cfg, paths)
    st = eng.status(dev)
    if st.state == "running":
        extra = f", Android {st.android}" if st.android else ""
        console.print(f"[green]●[/green] '{esc(dev.name)}' já está rodando ({esc(st.serial or '?')}{extra}).")
        return
    if st.state == "frozen":
        console.print(f"[dim]'{esc(dev.name)}' está suspenso; acordando...[/dim]")
    elif st.state == "booting":
        console.print(f"[dim]'{esc(dev.name)}' já está iniciando; aguardando...[/dim]")
    else:
        console.print(f"Iniciando '{esc(dev.name)}' ({esc(eng.label)})...")
    with console.status("Iniciando...", spinner="dots") as status:
        st = eng.start(
            dev,
            headless=headless,
            timeout=timeout,
            on_status=lambda m: status.update(f"[bold]{esc(m)}[/bold]"),
        )
    extra = f", Android {esc(st.android)}" if st.android else ""
    console.print(
        f"[green]●[/green] '{esc(dev.name)}' pronto ({DeviceState.label(st.state)}, {esc(st.serial or '?')}{extra})."
    )
    console.print(
        f"[dim]Próximos passos: spookdroid store {esc(dev.name)}  ·  spookdroid apps  ·  spookdroid ui {esc(dev.name)}[/dim]"
    )


@app.command()
def stop(
    device: Annotated[Optional[str], typer.Argument(help="Dispositivo (padrão: o dispositivo padrão).")] = None,
) -> None:
    """Desliga o dispositivo (AVD) ou encerra a sessão do Waydroid."""
    cfg, paths, reg = _load_state()
    dev = _resolve_device(device, cfg, reg, paths)
    eng = _engine(dev, cfg, paths)
    msg = eng.stop(dev)
    console.print(f"[green]✓[/green] {esc(msg)}")


@app.command()
def status(
    device: Annotated[Optional[str], typer.Argument(help="Dispositivo (padrão: o dispositivo padrão).")] = None,
) -> None:
    """Mostra o estado detalhado do dispositivo."""
    cfg, paths, reg = _load_state()
    dev = _resolve_device(device, cfg, reg, paths)
    eng = _engine(dev, cfg, paths)
    st = eng.status(dev)
    default = _effective_default(cfg, reg)
    table = Table.grid(padding=(0, 2))
    table.add_column(style="bold")
    table.add_column()
    table.add_row("Dispositivo", esc(dev.name) + (" [dim](padrão)[/dim]" if dev.name == default else ""))
    table.add_row("Motor", f"{esc(eng.label)} [dim]({dev.engine})[/dim]")
    table.add_row("Estado", _state_markup(st.state) + (f" — {esc(st.detail)}" if st.detail else ""))
    table.add_row("ADB", esc(st.serial or "—"))
    if st.state == "running" and st.serial:
        adb = eng.adb(dev)
        android = st.android or adb.android_version() or "?"
        sdk_int = adb.sdk_int()
        table.add_row("Android", esc(f"{android}" + (f" (API {sdk_int})" if sdk_int else "")))
        try:
            ps = "instalada" if adb.is_installed(PLAY_STORE_PACKAGE) else "não instalada"
            table.add_row("Play Store", ps)
            count = len(adb.list_packages(third_party_only=True))
            table.add_row("Apps de terceiros", str(count))
        except SpookDroidError:
            pass
    if dev.profile.get("avd_name"):
        table.add_row("AVD", f"{esc(dev.profile['avd_name'])} · imagem {esc(dev.profile.get('image', '?'))}")
    elif dev.profile.get("image"):
        table.add_row("Imagem", esc(dev.profile["image"]))
    console.print(Panel(table, title=f"SpookDroid · {dev.name}", title_align="left", border_style="cyan"))


@app.command()
def ui(
    device: Annotated[Optional[str], typer.Argument(help="Dispositivo (padrão: o dispositivo padrão).")] = None,
    timeout: Annotated[int, typer.Option("--timeout", "-t", help="Segundos máximos aguardando o boot, se precisar iniciar.")] = 600,
) -> None:
    """Mostra a janela do Android (AVD com janela; no Waydroid exibe a UI completa)."""
    cfg, paths, reg = _load_state()
    dev = _resolve_device(device, cfg, reg, paths)
    eng = _engine(dev, cfg, paths)
    st = eng.status(dev)
    if st.state != "running":
        _ensure_running(dev, eng, headless=False, timeout=timeout)
    msg = eng.show_ui(dev)
    console.print(f"[green]✓[/green] {esc(msg)}")


@app.command()
def store(
    device: Annotated[Optional[str], typer.Argument(help="Dispositivo (padrão: o dispositivo padrão).")] = None,
    search: Annotated[Optional[str], typer.Option("--search", "-s", help="Abre a Play Store já buscando por este termo.")] = None,
) -> None:
    """Abre a Google Play Store no Android (opcionalmente com uma busca)."""
    cfg, paths, reg = _load_state()
    dev = _resolve_device(device, cfg, reg, paths)
    eng = _engine(dev, cfg, paths)
    _ensure_running(dev, eng)
    msg = eng.open_store(dev, search)
    console.print(f"[green]✓[/green] {esc(msg)}")
    console.print(
        "[dim]Na primeira vez, faça login com sua conta Google na própria Play Store (janela do Android). "
        "A partir daí é só instalar apps normalmente por ela.[/dim]"
    )


@app.command()
def install(
    targets: Annotated[list[str], typer.Argument(help="Arquivo(s) .apk/.xapk/.apks/.apkm ou URL(s) http(s).")],
    device: Annotated[Optional[str], typer.Option("--device", "-d", help="Dispositivo alvo.")] = None,
    reinstall: Annotated[bool, typer.Option("--reinstall/--no-reinstall", help="Substituir app já instalado (-r).")] = True,
    grant: Annotated[bool, typer.Option("--grant/--no-grant", help="Conceder permissões runtime automaticamente (-g).")] = True,
) -> None:
    """Instala APKs (arquivo local, URL ou bundle com splits/OBB) no dispositivo."""
    cfg, paths, reg = _load_state()
    dev = _resolve_device(device, cfg, reg, paths)
    eng = _engine(dev, cfg, paths)
    _ensure_running(dev, eng)
    aapt2 = aapt2_for(cfg)
    for target in targets:
        if target.startswith(("http://", "https://")):
            console.print(f"Baixando [bold]{esc(target)}[/bold]...")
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
            console.print(
                f"Instalando [bold]{esc(meta.label)}[/bold] ({' · '.join(esc(d) for d in details) or bundle.kind}) "
                f"em '{esc(dev.name)}'..."
            )
            eng.install(dev, bundle.apks, bundle.obbs, reinstall=reinstall, grant=grant)
            if meta.package:
                reg.set_meta(
                    meta.package,
                    label=meta.label,
                    version=meta.version,
                    source="apk" if bundle.kind == "apk" else bundle.kind,
                    file=src.name,
                )
            hint = f" — abra com: spookdroid launch {meta.package}" if meta.package else ""
            console.print(f"[green]✓[/green] {esc(meta.label)} instalado{hint}")
        finally:
            bundle.cleanup()


@app.command()
def uninstall(
    package: Annotated[str, typer.Argument(help="Pacote do app (ex.: org.fdroid.fdroid).")],
    device: Annotated[Optional[str], typer.Option("--device", "-d", help="Dispositivo alvo.")] = None,
) -> None:
    """Desinstala um app pelo nome do pacote."""
    cfg, paths, reg = _load_state()
    dev = _resolve_device(device, cfg, reg, paths)
    eng = _engine(dev, cfg, paths)
    eng.adb(dev).uninstall(package)
    if package in reg.meta:
        del reg.meta[package]
        reg.save()
    console.print(f"[green]✓[/green] '{esc(package)}' desinstalado de '{esc(dev.name)}'.")


@app.command()
def apps(
    device: Annotated[Optional[str], typer.Argument(help="Dispositivo (padrão: o dispositivo padrão).")] = None,
    all_apps: Annotated[bool, typer.Option("--all", "-a", help="Incluir apps de sistema.")] = False,
    filter_: Annotated[Optional[str], typer.Option("--filter", "-f", help="Filtrar por texto no pacote ou nome.")] = None,
) -> None:
    """Lista os apps instalados no dispositivo."""
    cfg, paths, reg = _load_state()
    dev = _resolve_device(device, cfg, reg, paths)
    eng = _engine(dev, cfg, paths)
    adb = eng.adb(dev)
    third = set(adb.list_packages(third_party_only=True))
    packages = adb.list_packages(third_party_only=not all_apps)
    needle = (filter_ or "").lower().strip()
    rows: list[tuple[bool, str, str, str]] = []
    for pkg in packages:
        meta = reg.meta.get(pkg) or {}
        label = str(meta.get("label") or "")
        origin = str(meta.get("source") or "")
        if needle and needle not in pkg.lower() and needle not in label.lower():
            continue
        rows.append((pkg in third, pkg, label, origin))
    rows.sort(key=lambda r: (not r[0], r[1]))
    title = f"Apps em '{dev.name}'" + ("" if all_apps else " (de terceiros)")
    table = Table(title=title, title_justify="left", header_style="bold")
    table.add_column("Pacote")
    table.add_column("Nome")
    table.add_column("Origem")
    shown = rows[:400]
    for is_third, pkg, label, origin in shown:
        origin_cell = esc(origin) if origin else ("[dim]sistema[/dim]" if not is_third else "[dim]—[/dim]")
        table.add_row(esc(pkg), esc(label) if label else "[dim]—[/dim]", origin_cell)
    console.print(table)
    summary = f"{len(rows)} app(s)" + (f" — filtro: '{esc(filter_)}'" if filter_ else "")
    if len(rows) > len(shown):
        summary += f" (mostrando os {len(shown)} primeiros)"
    console.print(f"[dim]{summary}[/dim]")


@app.command()
def launch(
    target: Annotated[str, typer.Argument(help="Pacote exato ou parte do nome/rótulo do app (ex.: fdroid).")],
    device: Annotated[Optional[str], typer.Option("--device", "-d", help="Dispositivo alvo.")] = None,
) -> None:
    """Abre um app instalado no Android."""
    cfg, paths, reg = _load_state()
    dev = _resolve_device(device, cfg, reg, paths)
    eng = _engine(dev, cfg, paths)
    _ensure_running(dev, eng)
    adb = eng.adb(dev)
    package = _resolve_package(target, adb, reg)
    msg = eng.launch(dev, package)
    console.print(f"[green]✓[/green] {esc(msg)}")


@app.command("stop-app")
def stop_app(
    package: Annotated[str, typer.Argument(help="Pacote do app.")],
    device: Annotated[Optional[str], typer.Option("--device", "-d", help="Dispositivo alvo.")] = None,
) -> None:
    """Força o encerramento de um app."""
    cfg, paths, reg = _load_state()
    dev = _resolve_device(device, cfg, reg, paths)
    eng = _engine(dev, cfg, paths)
    msg = eng.adb(dev).force_stop(package)
    console.print(f"[green]✓[/green] {esc(msg)}")


@app.command()
def search(
    query: Annotated[str, typer.Argument(help="Termo de busca (nome, pacote ou descrição).")],
    limit: Annotated[int, typer.Option("--limit", "-n", help="Máximo de resultados.")] = 15,
    refresh: Annotated[bool, typer.Option("--refresh", help="Baixar o índice do F-Droid novamente.")] = False,
) -> None:
    """Busca apps no catálogo oficial do F-Droid."""
    cfg, paths, _reg = _load_state()
    index = FdroidIndex(paths, cfg, console)
    with console.status("Carregando o catálogo do F-Droid...", spinner="dots"):
        index.ensure_index(refresh=refresh)
        results = index.search(query, limit=limit)
    if not results:
        console.print(f"[yellow]Nenhum app encontrado no F-Droid para '{esc(query)}'.[/yellow]")
        return
    table = Table(title=f"F-Droid · busca por '{query}'", title_justify="left", header_style="bold")
    table.add_column("Pacote", style="cyan")
    table.add_column("Nome")
    table.add_column("Versão")
    table.add_column("Tam.", justify="right")
    table.add_column("Resumo", max_width=70)
    for info in results:
        table.add_row(
            esc(info.package),
            esc(info.label),
            esc(info.version or "—"),
            human_size(info.size) if info.size else "—",
            esc(info.summary or ""),
        )
    console.print(table)
    console.print("[dim]Instale com: spookdroid get <pacote>[/dim]")


@app.command()
def get(
    target: Annotated[str, typer.Argument(help="Pacote exato ou nome do app no F-Droid (ex.: org.fdroid.fdroid).")],
    device: Annotated[Optional[str], typer.Option("--device", "-d", help="Dispositivo alvo.")] = None,
    refresh: Annotated[bool, typer.Option("--refresh", help="Baixar o índice do F-Droid novamente.")] = False,
    launch_app: Annotated[bool, typer.Option("--launch", "-l", help="Abrir o app depois de instalar.")] = False,
) -> None:
    """Baixa um app do F-Droid (verificando sha256) e instala no dispositivo."""
    cfg, paths, reg = _load_state()
    dev = _resolve_device(device, cfg, reg, paths)
    eng = _engine(dev, cfg, paths)
    index = FdroidIndex(paths, cfg, console)
    with console.status("Consultando o catálogo do F-Droid...", spinner="dots"):
        index.ensure_index(refresh=refresh)
        info = index.resolve(target)
    console.print(
        Panel(
            f"[bold]{esc(info.label)}[/bold]  [dim]v{esc(info.version)} · {esc(info.package)}[/dim]\n"
            f"{esc(info.summary)}\n"
            f"[dim]F-Droid · {human_size(info.size)} · licença {esc(info.license or '?')} · sha256 {esc(info.sha256[:16])}…[/dim]",
            title="F-Droid",
            title_align="left",
            border_style="green",
        )
    )
    apk_path = index.fetch(info)
    _ensure_running(dev, eng)
    bundle = prepare_apk_source(apk_path, paths.tmp_dir, aapt2_for(cfg))
    try:
        console.print(f"Instalando [bold]{esc(info.label)}[/bold] em '{esc(dev.name)}'...")
        eng.install(dev, bundle.apks, bundle.obbs)
    finally:
        bundle.cleanup()
    reg.set_meta(info.package, label=info.label, version=info.version, source="fdroid", file=apk_path.name)
    console.print(f"[green]✓[/green] {esc(info.label)} instalado em '{esc(dev.name)}'.")
    if launch_app:
        console.print(f"[green]✓[/green] {esc(eng.launch(dev, info.package))}")
    else:
        console.print(f"[dim]Abra com: spookdroid launch {esc(info.package)}[/dim]")


@app.command()
def screenshot(
    device: Annotated[Optional[str], typer.Argument(help="Dispositivo (padrão: o dispositivo padrão).")] = None,
    output: Annotated[Optional[Path], typer.Option("--output", "-o", help="Arquivo de saída (.png).")] = None,
) -> None:
    """Salva um screenshot da tela do Android."""
    cfg, paths, reg = _load_state()
    dev = _resolve_device(device, cfg, reg, paths)
    eng = _engine(dev, cfg, paths)
    adb = eng.adb(dev)
    out = output.expanduser() if output else Path.cwd() / f"spookdroid-{dev.name}-{time.strftime('%Y%m%d-%H%M%S')}.png"
    if out.suffix.lower() != ".png":
        out = out.with_suffix(".png")
    adb.screencap(out)
    console.print(f"[green]✓[/green] Screenshot salvo em [bold]{esc(str(out.resolve()))}[/bold]")


@app.command(context_settings={"allow_extra_args": True, "ignore_unknown_options": True})
def shell(
    ctx: typer.Context,
    device: Annotated[Optional[str], typer.Option("--device", "-d", help="Dispositivo alvo.")] = None,
) -> None:
    """Executa um comando no Android via adb shell, ou abre um shell interativo.

    Exemplos: spookdroid shell -d pixel getprop ro.build.version.release
    spookdroid shell -d pixel -- "pm list packages | grep google"
    """
    cfg, paths, reg = _load_state()
    dev = _resolve_device(device, cfg, reg, paths)
    eng = _engine(dev, cfg, paths)
    adb = eng.adb(dev)
    args = list(ctx.args)
    if args and args[0] == "--":
        args = args[1:]
    if not args:
        console.print(f"[dim]adb shell interativo em '{dev.name}' (saia com Ctrl+D ou 'exit')[/dim]")
        cp = subprocess.run([adb.adb, "-s", adb.serial, "shell"])
        raise typer.Exit(code=cp.returncode)
    cp = adb.shell_cp(args, timeout=None)
    if cp.stdout:
        sys.stdout.write(cp.stdout)
        sys.stdout.flush()
    if cp.stderr:
        sys.stderr.write(cp.stderr)
        sys.stderr.flush()
    raise typer.Exit(code=cp.returncode)


@app.command()
def push(
    source: Annotated[Path, typer.Argument(help="Arquivo ou diretório local.")],
    remote: Annotated[str, typer.Argument(help="Destino no Android (ex.: /sdcard/Download/).")],
    device: Annotated[Optional[str], typer.Option("--device", "-d", help="Dispositivo alvo.")] = None,
) -> None:
    """Copia um arquivo/diretório do computador para o Android (adb push)."""
    cfg, paths, reg = _load_state()
    dev = _resolve_device(device, cfg, reg, paths)
    eng = _engine(dev, cfg, paths)
    src = source.expanduser()
    if not src.exists():
        raise InstallError(f"arquivo/diretório não encontrado: {source}")
    out = eng.adb(dev).push(src, remote)
    console.print(f"[green]✓[/green] {esc(out or 'arquivo enviado')}")


@app.command()
def pull(
    remote: Annotated[str, typer.Argument(help="Arquivo no Android (ex.: /sdcard/Download/foo.pdf).")],
    local: Annotated[Optional[Path], typer.Argument(help="Destino local (padrão: diretório atual).")] = None,
    device: Annotated[Optional[str], typer.Option("--device", "-d", help="Dispositivo alvo.")] = None,
) -> None:
    """Copia um arquivo do Android para o computador (adb pull)."""
    cfg, paths, reg = _load_state()
    dev = _resolve_device(device, cfg, reg, paths)
    eng = _engine(dev, cfg, paths)
    dest = local.expanduser() if local else Path.cwd() / (Path(remote.rstrip("/")).name or "arquivo")
    out = eng.adb(dev).pull(remote, dest)
    console.print(f"[green]✓[/green] {esc(out or f'arquivo salvo em {dest}')}")


# -------------------------------------------------------------------- config
config_app = typer.Typer(help="Mostra ou altera a configuração do SpookDroid.", no_args_is_help=True)
app.add_typer(config_app, name="config")


@config_app.command("show")
def config_show() -> None:
    """Mostra a configuração atual e os caminhos usados."""
    cfg, paths, _reg = _load_state()
    table = Table(title="Configuração", title_justify="left", header_style="bold")
    table.add_column("Chave")
    table.add_column("Valor")
    for key, value in config_as_dict(cfg).items():
        table.add_row(key, esc(str(value)) if value is not None else "[dim](automático)[/dim]")
    console.print(table)
    console.print(f"[dim]config: {paths.config_file}[/dim]")
    console.print(f"[dim]dados:  {paths.data_dir}[/dim]")


@config_app.command("set")
def config_set(
    key: Annotated[str, typer.Argument(help="Chave de configuração (veja 'spookdroid config show').")],
    value: Annotated[str, typer.Argument(help="Novo valor ('none' limpa campos opcionais).")],
) -> None:
    """Altera uma chave de configuração."""
    cfg, paths, _reg = _load_state()
    try:
        set_config_value(cfg, key, value, paths)
    except KeyError as exc:
        raise DeviceError(f"chave de configuração desconhecida: '{key}'") from exc
    except ValueError as exc:
        raise DeviceError(f"valor inválido para '{key}': {value!r}") from exc
    console.print(f"[green]✓[/green] {key} = {getattr(cfg, key)!r}")


# ---------------------------------------------------------------------- main
def main() -> None:
    try:
        app(prog_name="spookdroid")
    except SpookDroidError as exc:
        err_console.print(f"[bold red]erro:[/bold red] {esc(str(exc))}")
        raise SystemExit(1) from None
    except KeyboardInterrupt:
        err_console.print("\n[dim]interrompido[/dim]")
        raise SystemExit(130) from None


if __name__ == "__main__":
    main()
