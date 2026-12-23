# Spotify Connect для Яндекс Станции Миди

Установщик официального клиента [Spotify Soloist](https://developer.spotify.com/documentation/soloist)
для рутованной Яндекс Станции Миди (`Yandex-Station-Midi`, `aarch64` ядро 5.4, Buildroot `armhf`).
Колонка появляется в приложении Spotify как устройство Connect и играет музыку через родной
звуковой стек (`aplay` → `softvol Master` → `dmix`), Алиса при этом говорит поверх неё.
Громкость музыки управляется штатным регулятором `Master` (кнопки, голос «Алиса, громче / тише»,
приложение Яндекса) без двойного ослабления, а с
[Quasar Bridge](https://hackalice.me/recipes/llm/#quasar-bridge) (или локальным `alice-text` через
`soloist-ctl.sh`) работают голосовые команды управления.

*English: an installer of Spotify Soloist (official Spotify Connect client) for a rooted Yandex
Station Midi. It builds a private Debian trixie `arm64` runtime on your computer (no chroot,
no bind mounts, no kernel ABI tweaks) and installs it over SSH or ADB with a checked,
rolled-back-on-error install. The Soloist binary is not stored here.*

![Что работает на колонке: arm64 Soloist → PulseAudio → audio-gate → родной 32-битный aplay → softvol Master и общий dmix с Алисой](docs/diagrams/architecture.svg)

**Проверено на:** Яндекс Станция Миди (`cucumber`), ядро `5.4.180 aarch64`,
Buildroot 2023.11.1 (`glibc 2.36 armhf`), прошивка `0.374.1.31.4854528605.20261113.165`,
Soloist `2.1.1.7 (linux/aarch64)`, PulseAudio `17.0`, аккаунт Spotify Premium. Проверены установка
и инкрементальное обновление по SSH (`dropbear :2222`), `--dry-run` по ADB (`:5555`),
обнаружение по mDNS (`_spotify-connect._tcp.local` → LAN IPv4), вход в аккаунт, реальное
воспроизведение через `dmix` (96 кГц) одновременно с Алисой, освобождение PCM после паузы и
сосуществование с AirPlay 2 (`shairport-sync` / `avahi-daemon`).

> [!WARNING]
> Это эксперимент. Служба снимает link-local адрес `169.254.x.x` с интерфейса `p2p0` и пишет
> init-скрипт `/etc/init.d/S98soloist` в rootfs (перемонтируя `/` в `rw` только на время копирования
> с последующей проверкой возврата в `ro`). Нативный `arm64` Soloist **не трогает** системные
> настройки ядра (`cp15_barrier` остаётся штатным). Сборка Soloist перестаёт работать через 90 дней
> после даты сборки — её нужно [обновлять](#обновление-soloist).
> Колонку при проблемах не сбрасывайте кнопкой: сначала [откат](#откат).

## Чем Миди отличается от Лайт

- **Нативный `arm64` (`aarch64`) без chroot и без `cp15_barrier`.** У Миди 64-битное ядро `5.4.180`
  и 974 МБ ОЗУ. Комплект собирает приватный `arm64` рантайм Debian trixie (`ld-linux-aarch64.so.1`),
  поэтому 32-битный баг `cp15_barrier` вообще не возникает и sysctl ядра не изменяется.
- **Звук через родной 32-битный `aplay`.** Системный `maind` на Миди 32-битный (`armhf`) и использует
  общий `dmix` (`ipc_key 1024`, 4 канала, 96 кГц). 64-битный PulseAudio в ALSA напрямую не лезет
  (исключая конфликт 32/64-битных структур `dmix` shm): он пишет сырой PCM в FIFO, а воспроизводит
  родной 32-битный `/usr/bin/aplay -D default` (`pcm.speakers` → `softvol Master` → `plug` → `dmix`).
- **Громкость без двойного ослабления (`VOLUME_MODE=master`).** На Миди `pcm.speakers` уже проходит
  через ALSA `Master Playback Volume`, которым управляет Алиса (`platformToOutputMap: 0→0, 1→49, 20→255`).
  Поэтому Soloist запускается с `-i 100` (не занижая громкость поверх `Master`), а ползунок в
  приложении Spotify работает как относительная подстройка 0–100 %. При желании можно включить
  `VOLUME_MODE=pin` (фиксирует поток Soloist на 100 %).
- **Каталог `/data/local/opt/soloist` и `S98soloist`.** На Миди `/bkupgrade` — это симлинк на раздел
  OTA (`/ota`), а на `/data` свободно >2 ГБ. Init-скрипт `S98soloist` стартует после `S94alsa`,
  `S97ap2` и `S97quasar`.
- **Установка по SSH (без `scp`) и ADB.** `deploy.py` умеет деплоить по SSH (`--ssh root@IP --port 2222`,
  потоковый `tar` в `ssh`, работает с `dropbear` без `scp`) и по ADB (`--serial IP:5555`).
- **API-ключ скрыт из `ps` (Soloist 2.x).** `run-soloist.sh` сохраняет ключ через `soloist setup-api-key`
  в `data/credentials/api_key` (`chmod 600`) и запускает Soloist без `-k` в командной строке
  (для старых сборок 1.x сохраняется автоматический откат на `-k`).

## Что понадобится

- root и доступ по SSH (`dropbear` на порту `2222`) или сетевой ADB (`:5555`);
- компьютер с Python 3.8+ и `ssh` (или `adb`); Windows, Linux или macOS (Docker не нужен);
- Spotify Premium и API-ключ Soloist: [developer.spotify.com/dashboard/soloist](https://developer.spotify.com/dashboard/soloist)
  (ключ привязан к аккаунту; не делитесь им и не добавляйте в git);
- ~50 МБ на `/data` (на Миди свободно >2 ГБ) и до 32 МБ ОЗУ под `tmpfs`-кэш треков (из 974 МБ).

## Установка

![Как ставится комплект: build-kit.py собирает arm64 kit/, deploy.py копирует его по SSH или ADB, install.sh проверяет, заменяет и запускает, при сбое откатывает](docs/diagrams/install-flow.svg)

На Windows вместо `python3` пишите `python` или `py`.

1. **Соберите комплект на компьютере:**

   ```sh
   python3 build/build-kit.py --out kit
   ```

   По умолчанию собирается `arm64` комплект для Станции Миди (для Станции Лайт — `--arch armhf`).
   Скрипт скачивает индекс Debian 13 (trixie, `arm64`), считает зависимости `libc6`, `libatomic1`,
   `libpulse0` и `pulseaudio`, скачивает ~134 пакета (~56 МБ) со сверкой SHA256, отбирает по ELF
   `DT_NEEDED` и списку `dlopen` (`libgcc_s.so.1`, `libpulse.so.0`) только нужные 36 библиотек и
   скачивает `arm64` Soloist с CDN Spotify. Результат — каталог `kit/` (~48 МБ) с `MANIFEST.sha256`
   и `BUILD-INFO`.

   Для повторяемой сборки: `--snapshot 20261121T000000Z` и `--soloist-sha256 …`. Подпись индекса
   Debian проверяется с `--keyring /usr/share/keyrings/debian-archive-keyring.gpg` (нужен `gpgv`).

2. **Положите ключ в файл** на компьютере, например `soloist.key` (одна строка; `*.key` и `api.key`
   исключены в `.gitignore`).

3. **Поставьте на колонку по SSH (рекомендуется для Миди):**

   ```sh
   python3 deploy.py --kit kit --ssh root@IP_КОЛОНКИ --port 2222 --key soloist.key --dry-run
   python3 deploy.py --kit kit --ssh root@IP_КОЛОНКИ --port 2222 --key soloist.key
   ```

   Или по ADB:

   ```sh
   python3 deploy.py --kit kit --serial IP_КОЛОНКИ:5555 --key soloist.key --dry-run
   python3 deploy.py --kit kit --serial IP_КОЛОНКИ:5555 --key soloist.key
   ```

   `--dry-run` показывает план без изменений. Дальше `deploy.py` проверяет root, архитектуру, место
   и утилиты busybox, копирует комплект в `/data/local/opt/soloist.new` (совпавшие файлы связываются
   жёсткой ссылкой, остальные передаются одним `tar`-потоком по SSH или через `adb push`), кладёт
   ключ в `etc/api.key` с правами `600` и запускает `install.sh` в отвязанной сессии. Тот сверяет
   `MANIFEST.sha256`, пробно запускает `soloist --version` и `pulseaudio --version`, останавливает
   старую службу, переносит ключ, настройки и вход в аккаунт (`data/`), ставит `/etc/init.d/S98soloist`
   и запускает службу. При любом сбое после остановки старой версии выполняется полный откат
   (старый каталог, прежний init-скрипт, `rootfs` снова `ro`, перезапуск прежней службы).

4. В приложении Spotify выберите устройство «Станция Миди».

Настройки — `/data/local/opt/soloist/etc/soloist.conf`, образец —
[`device/soloist.conf.example`](device/soloist.conf.example): имя устройства, интерфейсы,
размер `tmpfs`-кэша, режим громкости (`VOLUME_MODE`), фиксированный порт WebSocket (`WS_ADDR`).

## Использование

- Служба: `/etc/init.d/S98soloist {start|stop|restart|status}`.
- Управление через CLI: `/data/local/opt/soloist/soloist-ctl.sh {status|now --json|play|pause|next|prev|volume 0-100|activate|deactivate}`.
- Не запускать при следующей загрузке: `touch /data/local/opt/soloist/disabled`
  (работающую службу это не останавливает).
- Логи в ОЗУ: `/tmp/soloist-run/{svc,soloist,gate,pulse,voice,volume}.log`, ротация после 256 КБ (`.1`).

**Громкость.** По умолчанию (`VOLUME_MODE=master`) Soloist стартует с `-i 100`, а громкостью
управляет штатный ALSA `Master Playback Volume` (сенсорные кнопки, «Алиса, громче / тише»,
приложение Яндекса) — музыка и Алиса меняются синхронно и без двойного ослабления. Ползунок в
приложении Spotify регулирует громкость музыки в пределах 0–100 % от текущей громкости станции.
Чтобы закрепить внутренний поток Soloist всегда на 100 %, укажите `VOLUME_MODE=pin` в `soloist.conf`.
Для колонок, где `aplay -D default` не следует за Алисой (Станция Лайт), доступен `VOLUME_MODE=alice`.

**Голосовое управление.**
- Через Quasar Bridge (`/tmp/quasar-conv.jsonl`): `spotify-voice.sh` слушает журнал и выполняет
  «пауза / включи / следующий трек / предыдущий трек в спотифай». Если журнала нет, процесс спит
  без нагрузки.
- Через `alice-text` (`ap2/voice-spotify.sh`): укажите `CTL_PREFIX=/data/local/opt/soloist/soloist-ctl.sh`
  и `CTL_DATA=/data/local/opt/soloist/data`.

## Безопасность и секреты

- Бинарник Soloist, API-ключ (`*.key`, `api.key`, `credentials/`), сессия (`data/`) и локальный
  `soloist.conf` не хранятся в репозитории и исключены в [`.gitignore`](.gitignore).
- `deploy.py` передаёт API-ключ напрямую в `etc/api.key` с правами `600`, не выводя его в консоль.
- На Soloist 2.x `run-soloist.sh` сохраняет ключ через `soloist setup-api-key` в
  `data/credentials/api_key` (`700`/`600`) и запускает демон без `-k` в командной строке (`ps`);
  на случай вывода ключа в stdout/stderr `audio-gate.sh` вырезает его из логов.

## Обновление Soloist

Та же пара команд `build-kit.py` и `deploy.py` (флаг `--key` при обновлении не нужен — ключ и
сессия `data/` переносятся автоматически). Неизменённые библиотеки связываются жёсткими ссылками,
по сети копируются только обновлённые файлы.

## Откат

```sh
/etc/init.d/S98soloist stop &&
mount -o remount,rw / && rm -f /etc/init.d/S98soloist &&
mount -o remount,ro / && grep -q " / [^ ]* ro[, ]" /proc/mounts &&
rm -rf /data/local/opt/soloist
```

Каждый шаг выполняется, только если удался предыдущий.

## Файлы

| Файл | Где работает | Что делает |
|---|---|---|
| `build/build-kit.py` | компьютер | индекс Debian (`arm64`/`armhf`) → зависимости → `.deb` с SHA256 → ELF-замыкание → `kit/` |
| `deploy.py` | компьютер | копирует `kit/` по SSH (потоковый `tar`) или ADB и запускает `install.sh` на колонке |
| `device/install.sh` | колонка | проверка `MANIFEST.sha256`, пробный запуск, замена каталога, `S98soloist` в rootfs, откат при сбое |
| `device/soloist-svc.sh` | колонка | служба: сеть, `p2p0`, `tmpfs`-кэш 32 МБ, PulseAudio, `wait_net` (DNS/время), Soloist, автоперезапуск при `login failed` |
| `device/audio-gate.sh` | колонка | держит родной 32-битный `aplay` открытым только пока играет музыка (`chrt`/`nice`), закрывает по `SIGINT` |
| `device/soloist-ctl.sh` | колонка | обёртка `soloist ctl` через приватный загрузчик без chroot |
| `device/spotify-voice.sh` | колонка | голосовые команды по журналу Quasar Bridge → `soloist ctl` |
| `device/volume-sync.sh` | колонка | опциональный режим громкости (`pin` или `alice`; в режиме `master` на Миди не запускается) |
| `device/lib.sh`, `soloist.conf.example` | колонка | общие функции, автоопределение загрузчика `arm64`/`armhf` и настройки |
| `device/S98soloist` | колонка | init-скрипт (путь подставляет `install.sh`, запускается после `S94alsa`, `S97ap2`, `S97quasar`) |

## Тесты

```sh
python3 -m unittest discover -s build/tests -v   # сборщик (arm64 и armhf), любая ОС
BB=/usr/bin/busybox sh tests/run.sh              # скрипты колонки и deploy.py (SSH + ADB): Linux, python3
python3 tests/mutants.py                         # мутационное тестирование (проверка каждого инварианта)
```

## Лицензия

[MIT](LICENSE). Soloist, PulseAudio и библиотеки Debian, которые скачивает `build-kit.py`,
распространяются по своим лицензиям.
