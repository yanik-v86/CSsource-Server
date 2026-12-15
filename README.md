# Counter-Strike: Source LAN Server — KIBERone

Портативный Docker-сервер **Counter-Strike: Source** с современной веб-панелью для турниров.
Сделан по аналогии с проектом `CS-Server` (CS 1.6), но на движке Source: `srcds` и **Source RCON**.

## 📋 Компоненты

| Компонент | Версия | Источник |
|-----------|--------|----------|
| База образа | Debian 12 (bookworm-slim) | — |
| Игровой сервер | CS:S Dedicated Server (`srcds`) | SteamCMD App **232330** |
| RCON | Source RCON (TCP) | встроен в srcds |
| Веб-панель | Flask + Flask-SocketIO | — |

## 🚀 Быстрый старт

```bash
cd /home/nikolas/Projects/CSsource-Server
./start.sh
```

Первый запуск собирает образ: SteamCMD скачивает сервер CS:S (~4–5 ГБ), поэтому сборка может занять несколько минут.

## 🔌 Порты

| Сервис | Порт |
|--------|------|
| Игровой сервер | `27015` (UDP/TCP) |
| Веб-панель | `18081` (TCP) |

Подключение игроков: `connect <IP>:27015`
Веб-панель: `http://<IP>:18081`

## 🔐 Доступы

- Веб-панель: пароль `css_admin_2026` (`docker-compose.yml` → `WEB_PASSWORD`)
- RCON: `kiberone_css_rcon_2026` (`RCON_PASSWORD`, также синхронизируется в `server/cstrike/cfg/server.cfg`)

Пароли лучше сменить в `docker-compose.yml` перед использованием вне локальной сети.

## 🎛 Возможности веб-панели

- **Обзор** — live-статус сервера, карта, игроки, версия, адрес (обновление через Socket.IO без перезагрузки)
- **Игроки** — live-таблица (команда, SteamID, K/D, фраги, время, ping, loss), кик, бан, переименование и перевод в T/CT/наблюдатели
- **События** — killfeed «кто кого убил» (оружие, команда, тимкиллы), лента подключений/выходов/смены команд/чата и статистика K/D
- **Приветствие** — сообщение при подключении игрока (личное через SourceMod или в общий чат) + MOTD-экран в игре
- **Матч** — условие победы «до N побед» (`mp_winlimit`), максимум раундов, время раунда/заморозки/закупки, C4, стартовые деньги, friendly fire, alltalk, автобаланс, турнирный режим
- **Сервер** — имя, пароль на вход, RCON пароль, LAN-режим, голосовой чат, регион
- **Карты** — смена карты в один клик (список из `cstrike/maps`), mapcycle, готовые конфиги (`match_3x3`, `match_4x4`, `match_5x5`, `warmup`, `public`)
- **Турнир** — счёт серии по картам (BO1/BO3/BO5/BO7), автоопределение «до N карт»
- **Консоль RCON** — выполнение произвольных команд с выводом
- Быстрые действия: перезапуск раунда/матча, сообщение в чат

Статистика обновляется в реальном времени через **Socket.IO** (локальный клиент, работает без интернета).

## 🗂 Структура

```
CSsource-Server/
├── Dockerfile                  # Debian 12 + SteamCMD + CS:S Dedicated Server
├── docker-compose.yml          # Оркестрация (порты 27015/18081)
├── docker-entrypoint.sh        # Запуск панели и srcds
├── start.sh / stop.sh / restart.sh / status.sh
├── server/cstrike/cfg/         # конфиги сервера (монтируются отдельными файлами)
│   ├── server.cfg
│   ├── match_3x3.cfg
│   ├── match_4x4.cfg
│   ├── match_5x5.cfg
│   ├── warmup.cfg
│   └── public.cfg
├── server/cstrike/mapcycle.txt # ротация карт
├── web/                        # Flask + Socket.IO панель
│   ├── app.py
│   ├── rcon.py                 # Source RCON (TCP)
│   ├── status_parser.py        # парсер вывода `status`
│   ├── templates/
│   └── static/
├── data/                       # состояние турнира (tournament.json)
└── logs/                       # логи CS:S
```

## ⚙️ Конфиги матчей

- `match_3x3.cfg`, `match_4x4.cfg`, `match_5x5.cfg` — турнирные
- `warmup.cfg` — разминка
- `public.cfg` — публичный режим

Файлы лежат в `server/cstrike/cfg/` и примонтированы в контейнер, поэтому изменения сохраняются между перезапусками.

«До N побед» задаётся в панели (вкладка **Матч**) через `mp_winlimit`:
`0` — без лимита, `2` — до 2 побед, `3` — до 3 побед и т.д.

## 🎯 Killfeed, приветствие и состав команд

- **Killfeed** строится по логам `cstrike/logs/*.log` (`log on`, `sv_logfile 1`): видны имена убийц и жертв, команды, оружие, тимкиллы. Вкладка **События** показывает полную ленту и статистику K/D.
- **Приветствие** настраивается во вкладке **Сервер**: текст с подстановкой `{name}` отправляется при входе игрока (при установленном SourceMod — лично через `sm_psay`, иначе в общий чат), плюс генерируется `cstrike/motd.txt` для внутриигрового экрана.
- **Имена и команды**: в таблице игроков есть кнопки **CT / T / SPEC / Имя**. Они используют SourceMod-команды `sm_kteam` (собственный плагин `server/sourcemod/kiberone_team.sp`) и `sm_rename`. SourceMod и Metamod:Source устанавливаются в образ при сборке (`./stop.sh && ./start.sh`). Без пересборки образа кнопки вернут подсказку, а приветствие продолжит работать через общий чат.

## 🌍 Публичный сервер (GSLT)

Для листинга в интернет-списке Source-серверам нужен **Game Server Login Token**:

1. Получите токен на https://steamcommunity.com/dev/managegameservers (App ID `232330`).
2. Запустите с токеном:
   ```bash
   GSLT=ваш_токен ./start.sh
   ```
3. В `docker-compose.yml` установите `SV_LAN=0`, если сервер должен быть доступен в интернете.

Без токена сервер работает для LAN и прямого подключения `connect IP:27015`.

## 🛠 Диагностика

```bash
docker compose logs -f          # логи контейнера (панель + srcds)
docker compose ps               # статус
docker compose down && ./start.sh

# проверить, что порт слушается
ss -lunpt | grep 27015

# Source RCON вручную (если установлен rcon-cli)
rcon -a 127.0.0.1:27015 -p kiberone_css_rcon_2026 status

# либо через панель: вкладка «Обзор» → Консоль RCON
```

Логи CS:S: `./logs/` (файлы `L*.log`).
Консольный лог: `cstrike/console.log` внутри контейнера.

### Возможные проблемы

- **`WARNING: Failed to load 32-bit libtinfo.so.5`** — предупреждение старого `srcds_linux` о библиотеке ncurses 5. На работу сервера не влияет. Если нужно убрать его в своём образе, добавьте в `Dockerfile` пакет `libtinfo6:i386` и симлинк на `libtinfo.so.5`.
- **`Unable to initialize Steam`** — проверьте, что в контейнере существует `~/.steam/sdk32/steamclient.so` (entrypoint создаёт симлинк автоматически).
- **Порт 27015 занят** — измените `PORT` и `RCON_PORT` в `docker-compose.yml` (оба должны совпадать).
- **Панель показывает OFFLINE при живом сервере** — проверьте, что `RCON_PASSWORD` в `docker-compose.yml` совпадает с паролем в `server.cfg`; entrypoint синхронизирует его при старте.

## 🔁 Отличия от CS 1.6 версии

| | CS 1.6 (`CS-Server`) | CS:S (`CSsource-Server`) |
|---|---|---|
| Движок | GoldSrc / HLDS | Source / `srcds` |
| Steam App | 90 | 232330 |
| RCON | GoldSrc RCON (UDP) | Source RCON (TCP) |
| Конфиги | `cstrike/*.cfg` | `cstrike/cfg/*.cfg` |
| Порт по умолчанию | 27016 | 27015 |
