# SpookDroid

Emulador Android controlável pela linha de comando, com foco em **rodar apps** e
**baixar/instalar apps** (Play Store, F-Droid, APK local, URL e bundles
`.xapk`/`.apks`/`.apkm`). Personalização do Android fica para as próximas etapas.

**Sem dependências de terceiros:** o SpookDroid usa somente a biblioteca padrão do Python
(`argparse`, `urllib`, `zipfile`, `tomllib`, etc.) e o **Android SDK oficial** (Android
Emulator QEMU/KVM, adb, aapt2 e a system image oficial `google_apis_playstore`). Não precisa
de `pip install`, Waydroid, Docker ou qualquer outro emulador/container.

> **iOS:** não está incluído. O iOS Simulator oficial só roda em macOS e só executa builds
> compilados para simulador (não roda IPA/App Store). O código mantém a interface de motores
> plugáveis (`spookdroid/engines/`) para permitir outros motores no futuro, mas hoje o foco é
> Android.

## Estado atual

- Motor **`avd`**: Android Emulator oficial do Android SDK (QEMU + KVM), com imagem
  `google_apis_playstore` (Play Store incluída). AVDs ficam em `~/.android/avd/spookdroid_<nome>`.
- Fontes de apps:
  - **Play Store**: abre a loja (e busca, com `-s`) na janela do Android. A instalação é
    feita pela própria Play Store depois do login manual com a conta Google.
  - **F-Droid**: catálogo oficial `index-v2.json` com cache local e verificação **sha256**;
    `search` e `get` (o `get` aceita pacote exato ou nome do app).
  - **APK local** ou **URL** (`http`/`https`), inclusive bundles com splits e OBB.
- Comandos de apoio: screenshot, shell adb, push/pull, desinstalar, encerrar app,
  diagnóstico do ambiente.

Validado neste ambiente (Arch Linux, KVM, Wayland/Hyprland) com o AVD `pixel`
(Android 16 / API 36, imagem `google_apis_playstore`).

## Requisitos

- Linux com **KVM** ativo (`/dev/kvm` legível/gravável pelo usuário; grupo `kvm`).
- Python **3.11+** (somente biblioteca padrão — nenhum pacote extra).
- **Android SDK** com `cmdline-tools` (`sdkmanager`/`avdmanager`), `platform-tools` (adb),
  `build-tools` (aapt2, para ler nome/versão dos APKs) e `emulator`.
  - O SpookDroid procura o SDK em `android_home`, `ANDROID_HOME`, `ANDROID_SDK_ROOT`,
    `~/Android/Sdk`, `~/Android/sdk`, `~/android-sdk`, `/opt/android-sdk`, `/opt/android`.
  - O primeiro `spookdroid create` baixa automaticamente `emulator`, `platform-tools` e a
    system image que faltarem (log em `~/.local/share/spookdroid/logs/sdkmanager.log`).

Instalação manual dos pacotes do SDK (exemplo):

```bash
~/Android/Sdk/cmdline-tools/latest/bin/sdkmanager \
  "platform-tools" "build-tools;36.0.0" "emulator" \
  "system-images;android-36;google_apis_playstore;x86_64"
```

## Instalação do SpookDroid

O projeto roda direto do diretório, sem `pip`:

```bash
cd ~/Projetos/spookdroid
ln -sf "$PWD/bin/spookdroid" ~/.local/bin/spookdroid
spookdroid --version
```

Opcionalmente, `pip install -e .` instala o entry point `spookdroid` (sem dependências).

## Atalho no desktop

`bin/spookdroid-start [dispositivo]` (padrão: `pixel`) inicia o AVD com janela ou foca a
janela principal se ele já estiver rodando; se estiver em headless, reinicia com janela. Ele
**não força tela cheia** — a janela respeita o Quickshell; tela cheia é só pelo atalho do
Hyprland (`SUPER+F`).

O atalho SpookDroid usa `assets/spookdroid.png` (ícone redondo) e fica em
`~/.local/share/applications/spookdroid.desktop`:

```bash
ln -sf "$PWD/bin/spookdroid-start" ~/.local/bin/spookdroid-start
install -Dm644 assets/spookdroid.png ~/.local/share/icons/hicolor/512x512/apps/spookdroid.png
update-desktop-database ~/.local/share/applications
```

(Instale também os tamanhos 16–256 px em `~/.local/share/icons/hicolor/<N>x<N>/apps/` para o
ícone ficar nítido em todos os contextos.) O atalho aparece na busca do Quickshell/launcher
como "SpookDroid".

A janela do emulador tem classe `Emulator`; para ela usar o mesmo ícone nos indicadores de
workspace/dock do Quickshell, crie `~/.local/share/applications/Emulator.desktop`:

```ini
[Desktop Entry]
Type=Application
Name=SpookDroid
Exec=/caminho/para/spookdroid/bin/spookdroid-start pixel
Icon=spookdroid
NoDisplay=true
StartupWMClass=Emulator
```

## Uso rápido

```bash
spookdroid doctor              # diagnóstico do ambiente (KVM, SDK, imagem, disco)
spookdroid devices             # dispositivos cadastrados e estado atual

spookdroid create pixel        # cria o AVD 'pixel' (baixa pacotes do SDK se faltarem)
spookdroid start pixel         # inicia com janela (restaura snapshot; ~4s se já existir)
spookdroid start pixel --headless   # inicia sem janela (automação; ~16–30s no boot frio)

spookdroid store pixel         # abre a Play Store (faça login na primeira vez)
spookdroid store pixel -s "fdroid"  # abre a Play Store já buscando por um termo

spookdroid apps pixel          # apps de terceiros instalados
spookdroid launch fdroid       # abre um app por pacote exato ou parte do nome/rótulo
spookdroid screenshot pixel -o tela.png
spookdroid shell -d pixel getprop ro.build.version.release

spookdroid stop pixel          # encerra o AVD (o snapshot é salvo)

./bin/spookdroid-start pixel   # atalho gráfico: inicia/foca a janela (sem forçar tela cheia)
```

### F-Droid e APKs

```bash
spookdroid search fdroid               # busca no catálogo oficial do F-Droid
spookdroid get org.fdroid.fdroid       # baixa (sha256), instala e registra a origem
spookdroid get fdroid --launch         # resolve pelo nome e abre depois de instalar

spookdroid install ./app.apk           # APK local (ou .xapk/.apks/.apkm/.zip)
spookdroid install https://site/app.apk
spookdroid install jogo.xapk -d pixel  # splits via install-multiple + OBBs em /sdcard/Android/obb/<pkg>
spookdroid uninstall org.fdroid.fdroid
spookdroid push arquivo.pdf /sdcard/Download/
spookdroid pull /sdcard/Download/arquivo.pdf ./local.pdf
```

## Comandos

| Comando | Descrição |
| --- | --- |
| `doctor [--strict]` | Checa KVM, sessão gráfica, adb, SDK, emulador, imagem, disco e catálogo. |
| `engines` | Lista motores (`avd`) e disponibilidade. |
| `devices` | Lista dispositivos cadastrados, motor, estado, serial adb e Android. |
| `create <nome> [--image ID] [--profile pixel_7] [--ram MB] [--cores N] [--gpu MODO] [--data-size 8G] [--default] [--no-install]` | Cria um AVD. |
| `start [dev] [--headless] [-t SEG]` | Liga o dispositivo e espera o boot. |
| `stop [dev]` | Encerra o AVD (salvando snapshot). |
| `status [dev]` | Estado detalhado (Android, API, Play Store, nº de apps etc.). |
| `ui [dev]` | Mostra a janela do AVD (inicia com janela se preciso). |
| `store [dev] [-s TERMO]` | Abre a Play Store, opcionalmente já buscando. |
| `install ALVO... [-d dev] [--reinstall/--no-reinstall] [--grant/--no-grant]` | Instala APK(s), bundles ou URLs. |
| `uninstall PACOTE [-d dev]` | Desinstala pelo pacote. |
| `apps [dev] [--all] [--filter TEXTO]` | Lista apps instalados (com origem: `fdroid`, `apk`, `xapk`...). |
| `launch ALVO [-d dev]` | Abre app por pacote exato ou parte do nome/rótulo (erro se ambíguo). |
| `stop-app PACOTE [-d dev]` | Força o encerramento do app. |
| `search TERMO [--limit N] [--refresh]` | Busca no F-Droid. |
| `get ALVO [-d dev] [--refresh] [--launch]` | Baixa do F-Droid, verifica sha256 e instala. |
| `screenshot [dev] [-o arq.png]` | Salva screenshot da tela do Android. |
| `shell [-d dev] [--] COMANDO...` | Executa comando via `adb shell` (ou abre shell interativo). |
| `push ORIGEM DESTINO [-d dev]` / `pull REMOTO [LOCAL] [-d dev]` | Transfere arquivos via adb. |
| `config show` / `config set CHAVE VALOR` | Mostra/altera a configuração. |

O dispositivo padrão fica em `default_device` na config; se não houver, usa o primeiro
dispositivo não automático. Nos comandos aceita `-d/--device <nome>` (ou argumento posicional
nos comandos que o suportam).

## Configuração e arquivos

- Config: `~/.config/spookdroid/config.toml` (ou `$SPOOKDROID_CONFIG`).
- Dados: `~/.local/share/spookdroid` (ou `$SPOOKDROID_HOME`):
  - `devices.json` — dispositivos e metadados de apps (rótulo, versão, origem).
  - `apks/` — APKs baixados (F-Droid/URL; reutilizados do cache).
  - `cache/fdroid-index-v2.json` — índice do F-Droid em cache (TTL padrão: 24 h).
  - `logs/` — `avd-<dev>.log`, `sdkmanager.log`.
  - `run/<dev>.json` — estado do processo do emulador AVD (pid, serial, porta, headless, gpu).
  - `tmp/` — extração temporária de bundles (limpa a cada instalação).

Chaves de configuração (`spookdroid config show`):

| Chave | Padrão | Descrição |
| --- | --- | --- |
| `default_device` | `None` (automático) | Dispositivo usado quando `-d` não é informado. |
| `default_engine` | `avd` | Motor padrão para novos dispositivos. |
| `android_home` | `None` (detecta) | Caminho do Android SDK. |
| `avd_image` | `system-images;android-36;google_apis_playstore;x86_64` | Imagem dos novos AVDs. |
| `avd_device` | `pixel_7` | Perfil de hardware (`avdmanager -d`). |
| `avd_ram_mb` / `avd_cores` | `4096` / `4` | RAM e CPUs dos AVDs. |
| `avd_gpu` | `auto` | Modo de GPU (`auto`, `host`, `swiftshader_indirect`...). |
| `avd_data_size` | `8G` | Tamanho da partição de dados. |
| `avd_screen_width` / `avd_screen_height` | `1920` / `1080` | Resolução do Android (paisagem 1080p). |
| `avd_screen_density` | `240` | Densidade (DPI) da tela do Android. |
| `avd_orientation` | `landscape` | Orientação inicial (`landscape` ou `portrait`). |
| `fdroid_index_url` / `fdroid_repo_url` | `https://f-droid.org/repo/...` | URLs do catálogo F-Droid. |
| `cache_ttl_hours` | `24` | Validade do cache do índice F-Droid. |

## Notas importantes

- **Tela, janela e apps:** os AVDs são criados com tela de **1920×1080 em paisagem** (densidade
  240), preenchendo a área útil de notebooks 1080p; cada app abre nessa tela (apps que pedem
  retrato giram automaticamente). A janela do emulador é uma janela normal do Hyprland: fica
  tileada e **respeita a barra/limites do Quickshell**. Tela cheia de verdade só pelo atalho de
  tela cheia do Hyprland (`SUPER+F`). A rotação é travada na orientação natural do AVD no boot
  (sem isso o Android pode iniciar em retrato e o conteúdo fica pequeno na janela paisagem) e o
  furo da câmera do perfil do aparelho é desligado (ele fica deslocado em paisagem). Se outro
  app estiver no mesmo workspace, o Hyprland divide a tela entre as janelas; a janela do
  emulador em si abre no tamanho tileado disponível.
- **GPU do AVD:** o SpookDroid usa sempre o mesmo modo de GPU (o do perfil) tanto com janela
  quanto em `--headless`. Trocar o renderer descarta o snapshot (o próximo boot é completo)
  e pode invalidar o userdata; não mude `avd_gpu` (ou `--gpu`) de um AVD já usado sem backup.
  Neste host (RTX 3050), `avd_gpu = host` usa a GPU de verdade; `auto` cai para renderização
  por software (Vulkan lavapipe + GLES swangle) e deixa a interface lenta.
- **Headless x janela:** o AVD pode alternar entre headless e janela mantendo os dados, desde
  que a GPU seja a mesma. `spookdroid ui` com o AVD rodando em headless orienta a parar e
  iniciar sem `--headless`. O `stop` encerra o emulador de forma limpa e o snapshot
  `default_boot` é restaurado no próximo `start` (rápido).
- **Play Store:** a imagem `google_apis_playstore` é a forma oficial de ter a Play Store no
  AVD; o SpookDroid não redistribui GMS. A conta Google é inserida manualmente na própria
  Play Store na primeira utilização (interface gráfica).
- **F-Droid e segurança:** o índice oficial `index-v2.json` é baixado uma vez e cacheado;
  downloads de APK são verificados contra o `sha256` publicado no índice. Bundles são
  extraídos com proteção contra path traversal; APKs com splits usam `adb install-multiple`
  e OBBs vão para `/sdcard/Android/obb/<pacote>/`.
- **Fontes não integradas:** APKPure/APKMirror retornam 403 para requisições automatizadas e
  não foram adicionadas; use APK local, URL direta ou F-Droid.
- **Códigos de saída:** erros (dispositivo inexistente, app ambíguo, dispositivo parado,
  falha de instalação etc.) saem com código 1 e mensagem em `stderr`.

## Desenvolvimento e testes

```bash
python3 -m compileall -q spookdroid
python3 -m unittest discover -s tests -v
```

Os testes usam apenas `unittest` da biblioteca padrão e não tocam no Android real
(executável `adb` falso, servidor HTTP local, APKs/ZIPs sintéticos, mocks). Há também um
teste que executa a CLI com `python3 -S` (sem `site-packages`) para garantir que nada de
terceiros é importado.

Estrutura:

```
bin/spookdroid              launcher sem pip
bin/spookdroid-start        atalho gráfico (inicia/foca o AVD; não força tela cheia)
assets/spookdroid.png       ícone redondo do atalho
spookdroid/
  cli.py                    comandos (argparse), resolução de dispositivo/pacote
  term.py                   tabelas/painéis/cores ANSI com biblioteca padrão
  config.py                 config TOML e caminhos
  registry.py               dispositivos e metadados de apps
  sdk.py                    descoberta do Android SDK, system images, AVDs
  adb.py                    wrapper do adb (install, monkey, intent, screencap, push/pull)
  apps.py                   inspeção/preparação de APKs, downloads, catálogo F-Droid
  doctor.py                 checagens do ambiente
  engines/
    base.py                 interface Engine + open_store/install
    avd.py                  motor Android Emulator (QEMU/KVM)
tests/                      testes unitários (unittest)
```

## Próximos passos (ideias)

- Personalização do Android: temas, resolução/DPI, localização, fontes, teclado, permissões.
- Perfis de dispositivo (tablet/dobrável/paisagem) e gerenciamento de snapshots pela CLI.
- Suporte a mais formatos/origens de APK e importação de contas/configurações.
- Avaliação de motores alternativos (o iOS continua fora do escopo em Linux).
