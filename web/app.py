import json
import os
import re
import secrets
import threading
import time
import uuid
from functools import wraps

from flask import (
    Flask, render_template, request, redirect, url_for,
    session, flash, jsonify,
)
from flask_socketio import SocketIO, emit

from rcon import RCON
from status_parser import parse_status, parse_users
from log_events import LogWatcher
from league import LeagueIntegration, LeagueError, normalize_steam64

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATE_DIR = os.environ.get('STATE_DIR', os.path.join(BASE_DIR, 'state'))
CSTRIKE_DIR = os.environ.get('CSTRIKE_DIR', '/home/csserver/css-server/cstrike')
MAPS_DIR = os.environ.get('MAPS_DIR', os.path.join(CSTRIKE_DIR, 'maps'))
CFG_DIR = os.environ.get('CFG_DIR', os.path.join(CSTRIKE_DIR, 'cfg'))
LOGS_DIR = os.environ.get('LOGS_DIR', os.path.join(CSTRIKE_DIR, 'logs'))
MOTD_PATH = os.path.join(CSTRIKE_DIR, 'motd.txt')
MOTD_TEXT_PATH = os.path.join(CSTRIKE_DIR, 'motd_text.txt')
STATS_PATH = os.path.join(STATE_DIR, 'stats.json')
REGISTRY_PATH = os.path.join(STATE_DIR, 'players.json')
REGISTRY_SETTINGS_PATH = os.path.join(STATE_DIR, 'registry.json')
SETTINGS_STATE_PATH = os.path.join(STATE_DIR, 'settings.json')
PANEL_CFG_PATH = os.path.join(CFG_DIR, 'panel.cfg')
SOURCEMOD_DIR = os.path.join(CSTRIKE_DIR, 'addons', 'sourcemod')
AUTH_CONFIG_PATH = os.path.join(SOURCEMOD_DIR, 'configs', 'letsplay_auth.txt')

app = Flask(__name__)
app.secret_key = os.environ.get('WEB_SECRET_KEY', 'change-me-secret')
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE='Lax',
)

socketio = SocketIO(app, cors_allowed_origins='*', async_mode='threading')

RCON_HOST = os.environ.get('RCON_HOST', '127.0.0.1')
RCON_PORT = int(os.environ.get('RCON_PORT', '27015'))
RCON_PASSWORD = os.environ.get('RCON_PASSWORD', 'change-me-rcon')
WEB_PASSWORD = os.environ.get('WEB_PASSWORD', 'change-me-web')
WEB_PORT = int(os.environ.get('WEB_PORT', '18081'))

# изменяемый в рантайме RCON-пароль (если админ меняет через панель)
_runtime = {'rcon_password': RCON_PASSWORD}

MATCH_CONFIGS = {
    'match_3x3': '3x3 — турнир',
    'match_4x4': '4x4 — турнир',
    'match_5x5': '5x5 — турнир',
    'warmup': 'Разминка',
    'public': 'Публичный режим',
}

# ---------------------------------------------------------------------------
# Схема настроек (рендерится в форму на фронте)
# ---------------------------------------------------------------------------
SETTINGS_SCHEMA = {
    'match': [
        {'cvar': 'mp_winlimit', 'label': 'Побед до конца карты (win limit)', 'type': 'number',
         'min': 0, 'max': 100, 'step': 1, 'help': '0 — без лимита. «До 2 побед» = 2'},
        {'cvar': 'mp_maxrounds', 'label': 'Максимум раундов', 'type': 'number',
         'min': 0, 'max': 200, 'step': 1, 'help': '0 — без лимита'},
        {'cvar': 'mp_roundtime', 'label': 'Время раунда (мин)', 'type': 'number',
         'min': 0.25, 'max': 60, 'step': 0.25},
        {'cvar': 'mp_freezetime', 'label': 'Заморозка (сек)', 'type': 'number',
         'min': 0, 'max': 60, 'step': 1},
        {'cvar': 'mp_buytime', 'label': 'Время закупки (мин)', 'type': 'number',
         'min': 0.1, 'max': 10, 'step': 0.25},
        {'cvar': 'mp_c4timer', 'label': 'Таймер C4 (сек)', 'type': 'number',
         'min': 10, 'max': 90, 'step': 1},
        {'cvar': 'mp_startmoney', 'label': 'Стартовые деньги', 'type': 'number',
         'min': 0, 'max': 16000, 'step': 100},
        {'cvar': 'mp_timelimit', 'label': 'Лимит времени карты (мин)', 'type': 'number',
         'min': 0, 'max': 120, 'step': 1, 'help': '0 — без лимита'},
        {'cvar': 'mp_friendlyfire', 'label': 'Friendly fire', 'type': 'bool'},
        {'cvar': 'sv_alltalk', 'label': 'Общий голосовой чат', 'type': 'bool'},
        {'cvar': 'mp_autoteambalance', 'label': 'Автобаланс команд', 'type': 'bool'},
        {'cvar': 'mp_limitteams', 'label': 'Лимит разницы команд', 'type': 'number',
         'min': 0, 'max': 10, 'step': 1},
        {'cvar': 'mp_tournament', 'label': 'Турнирный режим', 'type': 'bool'},
        {'cvar': 'mp_autokick', 'label': 'Автокик за teamkill', 'type': 'bool'},
        {'cvar': 'mp_forcecamera', 'label': 'Камера после смерти (0–2)', 'type': 'number',
         'min': 0, 'max': 2, 'step': 1, 'help': '0 — свободная, 1 — только своя команда, 2 — заблокирована'},
    ],
    'server': [
        {'cvar': 'hostname', 'label': 'Название сервера', 'type': 'text'},
        {'cvar': 'sv_password', 'label': 'Пароль на вход', 'type': 'text',
         'help': 'Пусто — без пароля'},
        {'cvar': 'rcon_password', 'label': 'RCON пароль', 'type': 'text',
         'help': 'Пусто — не менять. Для постоянного значения обновите docker-compose.yml'},
        {'cvar': 'sv_lan', 'label': 'LAN-режим', 'type': 'bool'},
        {'cvar': 'sv_voiceenable', 'label': 'Голосовой чат', 'type': 'bool'},
        {'cvar': 'sv_region', 'label': 'Регион сервера', 'type': 'number',
         'min': 0, 'max': 255, 'step': 1, 'help': '255 — мир, 3 — Европа'},
    ],
}

SETTING_CVARS = [item['cvar'] for group in SETTINGS_SCHEMA.values() for item in group]
TEXT_CVARS = {item['cvar'] for group in SETTINGS_SCHEMA.values()
              for item in group if item['type'] == 'text'}

_settings_cache = {'ts': 0.0, 'data': {}}
_settings_lock = threading.Lock()

# Настройки, применённые из панели, сохраняем и дублируем в panel.cfg,
# который server.cfg выполняет при каждой загрузке карты. Иначе server.cfg
# сбрасывает mp_winlimit/mp_maxrounds/mp_tournament и остальные настройки панели.
PERSIST_CVARS = [cvar for cvar in SETTING_CVARS if cvar != 'rcon_password']
PERSIST_SET = set(PERSIST_CVARS)

_clients = set()

# ---------------------------------------------------------------------------
# Killfeed / события / приветствие
# ---------------------------------------------------------------------------
log_watcher = LogWatcher(LOGS_DIR, state_path=STATS_PATH)

WELCOME_DEFAULT = {
    'enabled': True,
    'message': 'Добро пожаловать, {name}! Желаем удачной игры.',
    'motd_enabled': True,
    'motd': 'Добро пожаловать на турнирный сервер LETSPLAY.\n'
            'Чтобы войти в свою команду, нажмите Y — откроется чат — и введите: !login <пароль>\n'
            'Пароль выдаёт организатор. После входа сервер сам выдаст ваше имя и переведёт в команду.\n'
            'Затем дождитесь начала раунда.\n'
            '\n'
            'Основные клавиши:\n'
            'WASD — движение, мышь — обзор\n'
            'ЛКМ — стрелять, ПКМ — альтернативное действие\n'
            'B — меню покупки (в зоне закупки)\n'
            'Tab — таблица счёта и статистика\n'
            'E — использовать / заложить или обезвредить бомбу\n'
            'R — перезарядить, G — выбросить оружие\n'
            '1–5 — выбор оружия, Q — последнее оружие\n'
            'Ctrl — присесть, Shift — идти медленно, Пробел — прыжок\n'
            'Y — общий чат, U — чат команды, F — фонарик',
}

_welcome_lock = threading.Lock()
_welcome_cache = None
_welcome_sent = {}


def sourcemod_available() -> bool:
    """Установлен ли SourceMod и наш плагин управления командами."""
    return (
        os.path.isfile(os.path.join(SOURCEMOD_DIR, 'bin', 'sourcemod.2.css.so'))
        and os.path.isfile(os.path.join(SOURCEMOD_DIR, 'plugins', 'letsplay_team.smx'))
    )


def auth_plugin_available() -> bool:
    """Установлен ли SourceMod-плагин входа по паролю."""
    return (
        os.path.isfile(os.path.join(SOURCEMOD_DIR, 'bin', 'sourcemod.2.css.so'))
        and os.path.isfile(os.path.join(SOURCEMOD_DIR, 'plugins', 'letsplay_auth.smx'))
    )


# ---------------------------------------------------------------------------
# Регистрация игроков (вход по паролю -> имя + команда)
# ---------------------------------------------------------------------------
REGISTRY_TEAMS = ('ct', 't', 'spec')
PASSWORD_MIN_LENGTH = 3
PASSWORD_MAX_LENGTH = 64
PASSWORD_DEFAULT_LENGTH = 4
_registry_lock = threading.Lock()
_registry_settings_lock = threading.Lock()


def _clean_registry_name(value) -> str:
    name = re.sub(r'[\x00-\x1f\x7f\t"]', ' ', str(value or ''))
    return re.sub(r'\s+', ' ', name).strip()[:32]


def _clamp_password_length(value) -> int:
    try:
        length = int(value)
    except (TypeError, ValueError):
        return PASSWORD_DEFAULT_LENGTH
    return max(PASSWORD_MIN_LENGTH, min(PASSWORD_MAX_LENGTH, length))


def _read_registry_settings() -> dict:
    try:
        with open(REGISTRY_SETTINGS_PATH, encoding='utf-8') as f:
            stored = json.load(f)
    except (OSError, ValueError):
        return {}
    return stored if isinstance(stored, dict) else {}


def _write_registry_settings(data):
    try:
        os.makedirs(STATE_DIR, exist_ok=True)
        tmp = REGISTRY_SETTINGS_PATH + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, REGISTRY_SETTINGS_PATH)
    except OSError:
        pass


def get_password_length() -> int:
    """Длина автоматически генерируемых паролей игроков (3–64, по умолчанию 4)."""
    with _registry_settings_lock:
        stored = _read_registry_settings()
    if 'password_length' not in stored:
        return PASSWORD_DEFAULT_LENGTH
    return _clamp_password_length(stored.get('password_length'))


def set_password_length(value) -> int:
    length = _clamp_password_length(value)
    with _registry_settings_lock:
        stored = _read_registry_settings()
        stored['password_length'] = length
        _write_registry_settings(stored)
    return length


def get_registry_active_match_id() -> str:
    with _registry_settings_lock:
        stored = _read_registry_settings()
    return str(stored.get('active_match_id') or '')


def set_registry_active_match_id(match_id):
    with _registry_settings_lock:
        stored = _read_registry_settings()
        stored['active_match_id'] = str(match_id or '')
        _write_registry_settings(stored)


def _clean_password(value) -> str:
    value = str(value or '').strip()
    if not re.fullmatch(r'[^\s]{3,64}', value):
        return ''
    return value


def _gen_password(length=None) -> str:
    if length is None:
        length = get_password_length()
    length = _clamp_password_length(length)
    alphabet = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789'
    return ''.join(secrets.choice(alphabet) for _ in range(length))


def load_registry() -> list:
    players = []
    try:
        with open(REGISTRY_PATH, encoding='utf-8') as f:
            stored = json.load(f)
    except (OSError, ValueError):
        return players

    raw = stored.get('players') if isinstance(stored, dict) else stored
    if not isinstance(raw, list):
        return players

    for item in raw:
        if not isinstance(item, dict):
            continue
        name = _clean_registry_name(item.get('name'))
        password = _clean_password(item.get('password'))
        team = str(item.get('team') or 'spec').strip().lower()
        if team not in REGISTRY_TEAMS:
            team = 'spec'
        steamid = re.sub(r'[\s\x00-\x1f]', '', str(item.get('steamid') or ''))[:64]
        if not name or not password:
            continue
        enabled_raw = item.get('enabled', True)
        if isinstance(enabled_raw, str):
            enabled = enabled_raw.strip().lower() in ('1', 'true', 'on', 'yes')
        else:
            enabled = bool(enabled_raw)
        players.append({
            'id': str(item.get('id') or uuid.uuid4().hex[:12]),
            'name': name,
            'password': password,
            'team': team,
            'steamid': steamid,
            'enabled': enabled,
        })
    return players


def sync_auth_config(players=None):
    """Записать реестр в файл, который читает SourceMod-плагин letsplay_auth."""
    if players is None:
        players = load_registry()
    lines = [
        '# LETSPLAY CS:S auth registry (auto-generated by web panel)',
        '# password<TAB>name<TAB>team(ct|t|spec)<TAB>steamid(* = any)',
    ]
    for p in players:
        if not p.get('enabled', True):
            continue
        password = _clean_password(p.get('password'))
        name = _clean_registry_name(p.get('name'))
        team = str(p.get('team') or 'spec').strip().lower()
        if team not in REGISTRY_TEAMS:
            team = 'spec'
        steamid = re.sub(r'[\s\x00-\x1f]', '', str(p.get('steamid') or ''))[:64] or '*'
        if not password or not name:
            continue
        lines.append(f'{password}\t{name}\t{team}\t{steamid}')
    try:
        os.makedirs(os.path.dirname(AUTH_CONFIG_PATH), exist_ok=True)
        with open(AUTH_CONFIG_PATH, 'w', encoding='utf-8') as f:
            f.write('\n'.join(lines) + '\n')
    except OSError:
        pass


def save_registry(players):
    try:
        os.makedirs(STATE_DIR, exist_ok=True)
        with open(REGISTRY_PATH, 'w', encoding='utf-8') as f:
            json.dump({'players': players}, f, ensure_ascii=False, indent=2)
    except OSError:
        pass
    sync_auth_config(players)


def _reload_auth_plugin():
    try:
        if auth_plugin_available():
            get_rcon().send('sm_auth_reload')
    except Exception:
        pass


def get_auth_require() -> bool:
    """Текущее значение letsplay_auth_require на сервере."""
    if not auth_plugin_available():
        return False
    try:
        raw = get_rcon().send('letsplay_auth_require')
    except Exception:
        return False
    if not raw or raw.startswith('Ошибка') or 'Unknown command' in raw:
        return False
    value = _extract_cvar(raw, 'letsplay_auth_require')
    if not value:
        m = re.search(r'letsplay_auth_require\D+([01])\b', raw)
        value = m.group(1) if m else ''
    return value.strip().lower() in ('1', 'true', 'on')


def _welcome_path():
    return os.path.join(STATE_DIR, 'welcome.json')


def load_welcome(force=False) -> dict:
    global _welcome_cache
    with _welcome_lock:
        if _welcome_cache is not None and not force:
            return dict(_welcome_cache)

        data = dict(WELCOME_DEFAULT)
        try:
            with open(_welcome_path(), encoding='utf-8') as f:
                stored = json.load(f)
            if isinstance(stored, dict):
                for key in WELCOME_DEFAULT:
                    if key in stored:
                        data[key] = stored[key]
        except (OSError, ValueError):
            pass

        data['enabled'] = bool(data.get('enabled'))
        data['motd_enabled'] = bool(data.get('motd_enabled'))
        data['message'] = str(data.get('message') or '')[:200]
        data['motd'] = str(data.get('motd') or '')[:2000]
        _welcome_cache = data
        return dict(data)


def _build_motd_text(text, max_bytes=1900):
    """Собрать текстовый MOTD для CS:S.

    Клиент CS:S показывает содержимое InfoPanel "motd" как обычный текст,
    если оно не начинается с '<', и как HTML через встроенный браузер иначе.
    Встроенный HTML-браузер есть не во всех клиентах (в LAN/не-Steam сборках
    он часто пустой), поэтому отдаём приветствие обычным текстом.
    """
    text = str(text or '').replace('\r\n', '\n').replace('\r', '\n').strip()
    if not text:
        return ''
    if text.startswith('<'):
        text = ' ' + text
    out = []
    used = 0
    for ch in text:
        b = ch.encode('utf-8')
        if used + len(b) > max_bytes:
            break
        out.append(ch)
        used += len(b)
    return ''.join(out)


def _write_motd(config):
    """Сгенерировать cstrike/motd.txt и cstrike/motd_text.txt — экран приветствия в игре."""
    text = ''
    if config.get('motd_enabled'):
        text = str(config.get('motd') or '')
    plain = _build_motd_text(text)
    if plain:
        plain += '\n'
    for path in (MOTD_PATH, MOTD_TEXT_PATH):
        try:
            try:
                with open(path, encoding='utf-8', newline='') as f:
                    if f.read() == plain:
                        continue
            except OSError:
                pass
            with open(path, 'w', encoding='utf-8', newline='') as f:
                f.write(plain)
        except OSError:
            pass


def save_welcome(config):
    global _welcome_cache
    data = dict(WELCOME_DEFAULT)
    data.update({key: config[key] for key in WELCOME_DEFAULT if key in config})
    data['enabled'] = bool(data.get('enabled'))
    data['motd_enabled'] = bool(data.get('motd_enabled'))
    data['message'] = str(data.get('message') or '').replace('\n', ' ')[:200]
    data['motd'] = str(data.get('motd') or '')[:2000]

    try:
        os.makedirs(STATE_DIR, exist_ok=True)
        with open(_welcome_path(), 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    except OSError:
        pass

    with _welcome_lock:
        _welcome_cache = data
    _write_motd(data)
    return data


def _welcome_text(name):
    config = load_welcome()
    if not config.get('enabled'):
        return ''
    text = str(config.get('message') or '').replace('{name}', name)
    text = re.sub(r'[\r\n"]+', ' ', text).strip()[:180]
    return text


def send_welcome(name, uid):
    """Приветствие игроку: приватно через SourceMod либо всем в чат."""
    text = _welcome_text(name)
    if not text:
        return
    if sourcemod_available():
        result = get_rcon().send(f'sm_psay #{uid} "{text}"')
        if result.startswith('Ошибка') or 'Unknown command' in result:
            get_rcon().send(f'say "{text}"')
    else:
        get_rcon().send(f'say "{text}"')


def maybe_welcome(event):
    if event.get('replay') or event.get('type') != 'enter':
        return
    if event.get('is_bot'):
        return
    uid = str(event.get('uid') or '')
    if not uid:
        return
    now = time.time()
    if now - _welcome_sent.get(uid, 0) < 900:
        return
    _welcome_sent[uid] = now
    try:
        send_welcome(event.get('name') or 'игрок', uid)
    except Exception:
        pass


def events_payload(limit=100):
    return {
        'events': log_watcher.recent(limit),
        'stats': log_watcher.leaderboard(30),
        'sourcemod': sourcemod_available(),
    }



# ---------------------------------------------------------------------------
# Хелперы
# ---------------------------------------------------------------------------
def get_rcon() -> RCON:
    return RCON(RCON_HOST, RCON_PORT, _runtime['rcon_password'])


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not session.get('logged_in'):
            if request.path.startswith('/api/') or request.path.startswith('/socket.io'):
                return jsonify({'ok': False, 'error': 'unauthorized'}), 401
            return redirect(url_for('login'))
        return view(*args, **kwargs)
    return wrapped


def fetch_status() -> dict:
    raw = get_rcon().send_combined(['status', 'users'])
    if not raw or raw.startswith('Ошибка'):
        return {
            'online': False, 'error': raw, 'hostname': '', 'version': '',
            'map': '', 'players_count': 0, 'max_players': 0, 'players': [],
        }

    users_raw = ''
    users_marker = '<slot:userid:"name">'
    if users_marker in raw:
        status_raw, users_raw = raw.split(users_marker, 1)
    else:
        status_raw = raw

    data = parse_status(status_raw)
    users = parse_users(users_raw)
    for index, player in enumerate(data['players']):
        info = users.get(player['userid'])
        if info:
            player['slot'] = info['slot']
        if player['slot'] is None:
            player['slot'] = index

    data['online'] = True
    if not data.get('address') or '?' in data['address']:
        data['address'] = f'LAN · порт {RCON_PORT}'
    log_watcher.decorate_players(data['players'])
    return data


def list_maps():
    try:
        return sorted(
            f[:-4] for f in os.listdir(MAPS_DIR) if f.lower().endswith('.bsp')
        )
    except OSError:
        return []


def list_mapcycle():
    path = os.path.join(CSTRIKE_DIR, 'mapcycle.txt')
    try:
        with open(path, encoding='utf-8', errors='ignore') as f:
            return [ln.strip() for ln in f if ln.strip() and not ln.strip().startswith('//')]
    except OSError:
        return []


def _extract_cvar(raw: str, cvar: str) -> str:
    if not raw or raw.startswith('Ошибка'):
        return ''
    m = re.search(r'"\s*' + re.escape(cvar) + r'\s*"\s*=\s*"(.*?)"', raw)
    if not m:
        m = re.search(r'\b' + re.escape(cvar) + r'\b\s+is\s+"(.*?)"', raw)
    if not m:
        return ''
    value = m.group(1)
    if value in ('***', '****'):
        return ''
    return value


def get_settings(force=False):
    now = time.time()
    with _settings_lock:
        if not force and _settings_cache['data'] and now - _settings_cache['ts'] < 5:
            return dict(_settings_cache['data'])

    raw = get_rcon().send_combined(SETTING_CVARS)
    data = {cvar: _extract_cvar(raw, cvar) for cvar in SETTING_CVARS}
    data['rcon_password'] = ''  # защищённый cvar: не показываем и не перезаписываем

    with _settings_lock:
        _settings_cache['ts'] = time.time()
        _settings_cache['data'] = data
    return dict(data)


def load_saved_settings():
    try:
        with open(SETTINGS_STATE_PATH, encoding='utf-8') as f:
            stored = json.load(f)
    except (OSError, ValueError):
        return {}
    if not isinstance(stored, dict):
        return {}
    return {cvar: str(value) for cvar, value in stored.items() if cvar in PERSIST_SET}


def write_panel_cfg(values):
    """Перезаписать cstrike/cfg/panel.cfg значениями из панели."""
    lines = [
        '// LETSPLAY CS:S panel settings (auto-generated, do not edit)',
        '// Executed from server.cfg on every map load.',
    ]
    for group in SETTINGS_SCHEMA.values():
        for item in group:
            cvar = item['cvar']
            if cvar not in values or cvar not in PERSIST_SET:
                continue
            value = _sanitize(item, values[cvar])
            if value is None:
                continue
            lines.append(f'{cvar} "{value}"' if cvar in TEXT_CVARS else f'{cvar} {value}')
    lines.append('')
    os.makedirs(CFG_DIR, exist_ok=True)
    with open(PANEL_CFG_PATH, 'w', encoding='utf-8') as f:
        f.write('\n'.join(lines))


def save_panel_settings(updates):
    data = load_saved_settings()
    for cvar, value in updates.items():
        if cvar in PERSIST_SET and value is not None:
            data[cvar] = str(value)
    try:
        os.makedirs(STATE_DIR, exist_ok=True)
        with open(SETTINGS_STATE_PATH, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    except OSError:
        pass
    try:
        write_panel_cfg(data)
    except OSError:
        pass
    return data


def _sanitize(item, value):
    if item['type'] == 'bool':
        return '1' if str(value) in ('1', 'true', 'on', 'yes', 'True') else '0'
    if item['type'] == 'number':
        try:
            f = float(value)
        except (TypeError, ValueError):
            return None
        if item.get('min') is not None and f < item['min']:
            f = item['min']
        if item.get('max') is not None and f > item['max']:
            f = item['max']
        return str(int(f)) if float(f).is_integer() else str(f)
    # text
    value = str(value).replace('"', "'").replace('\n', ' ').replace('\r', ' ').strip()
    return value[:128]


# ---------------------------------------------------------------------------
# Турнирная серия (состояние в JSON)
# ---------------------------------------------------------------------------
SERIES_DEFAULT = {
    'name': '', 'format': 'BO3', 'ct': 0, 't': 0, 'maps': [],
    # названия команд для слотов ct (команда A) и t (команда B) в матче лиги
    'team_ct_name': '', 'team_t_name': '',
    # счёт текущей карты (победы в раундах), обновляется по логам CS:S
    'round_ct': 0, 'round_t': 0, 'map': '', 'last_map_winner': '',
    'round_winlimit': 0, 'round_maxrounds': 0,
    # опциональные боты в турнирном матче
    'bots_enabled': False, 'bots_per_team': 1,
    # вычисляемые поля: серия завершена, победитель серии ('ct' / 't')
    'finished': False, 'winner': '',
}
FORMAT_TARGET = {'BO1': 1, 'BO3': 2, 'BO5': 3, 'BO7': 4}
BOTS_MAX_PER_TEAM = 5
_series_lock = threading.RLock()
_match_lock = threading.Lock()
_match_state = {'ended': None}
_match_force = {'ts': 0.0}
league = None  # LeagueIntegration, создаётся ниже после определения хелперов
# Отложенная смена карты, если сервер не завершил её сам (например, при
# тестировании без игроков в одной из команд движок не начисляет очки).
_pending_map_end = {}


def series_winner(data):
    """Победитель серии по формату (кто первым взял нужное число карт)."""
    target = FORMAT_TARGET.get(data.get('format'), 2)
    wins = {'ct': 0, 't': 0}
    for side in data.get('maps') or []:
        if side in wins:
            wins[side] += 1
            if wins[side] >= target:
                return side
    try:
        ct = max(0, int(data.get('ct') or 0))
        t = max(0, int(data.get('t') or 0))
    except (TypeError, ValueError):
        ct = t = 0
    if ct >= target and t >= target:
        return 'ct' if ct >= t else 't'
    if ct >= target:
        return 'ct'
    if t >= target:
        return 't'
    return ''


def series_is_finished(data):
    return bool(series_winner(data))


def _series_path():
    return os.path.join(STATE_DIR, 'tournament.json')


def load_series():
    data = {}
    try:
        with open(_series_path(), encoding='utf-8') as f:
            stored = json.load(f)
        if not isinstance(stored, dict):
            stored = {}
        if stored.get('format') not in FORMAT_TARGET:
            stored['format'] = 'BO3'
        for key in SERIES_DEFAULT:
            data[key] = stored.get(key, SERIES_DEFAULT[key])
    except (OSError, ValueError):
        data = {key: value for key, value in SERIES_DEFAULT.items()}

    if data.get('format') not in FORMAT_TARGET:
        data['format'] = 'BO3'
    for key in ('ct', 't', 'round_ct', 'round_t', 'round_winlimit', 'round_maxrounds'):
        try:
            data[key] = max(0, int(data.get(key) or 0))
        except (TypeError, ValueError):
            data[key] = 0
    maps = data.get('maps')
    data['maps'] = [side for side in maps if side in ('ct', 't')] if isinstance(maps, list) else []
    data['name'] = str(data.get('name') or '')
    data['team_ct_name'] = str(data.get('team_ct_name') or '')
    data['team_t_name'] = str(data.get('team_t_name') or '')
    data['map'] = str(data.get('map') or '')
    data['last_map_winner'] = str(data.get('last_map_winner') or '')
    data['bots_enabled'] = str(data.get('bots_enabled')).lower() in ('1', 'true', 'on', 'yes')
    try:
        data['bots_per_team'] = max(0, min(BOTS_MAX_PER_TEAM, int(data.get('bots_per_team') or 0)))
    except (TypeError, ValueError):
        data['bots_per_team'] = 1
    winner = series_winner(data)
    data['winner'] = winner
    data['finished'] = bool(winner)
    return data


def save_series(data):
    try:
        os.makedirs(STATE_DIR, exist_ok=True)
        with open(_series_path(), 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    except OSError:
        pass


# ---------------------------------------------------------------------------
# Уведомление о победе в турнире (хранится до нажатия кнопки «Оглашено»)
# ---------------------------------------------------------------------------
def _notification_path():
    return os.path.join(STATE_DIR, 'tournament_notification.json')


def load_notification():
    """Активное уведомление о победе в серии или None."""
    try:
        with open(_notification_path(), encoding='utf-8') as f:
            stored = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(stored, dict) or not stored.get('active'):
        return None
    if stored.get('winner') not in ('ct', 't'):
        return None
    try:
        return {
            'id': str(stored.get('id') or ''),
            'active': True,
            'winner': stored['winner'],
            'name': str(stored.get('name') or ''),
            'format': str(stored.get('format') or 'BO3'),
            'ct': max(0, int(stored.get('ct') or 0)),
            't': max(0, int(stored.get('t') or 0)),
            'team_ct_name': str(stored.get('team_ct_name') or ''),
            'team_t_name': str(stored.get('team_t_name') or ''),
            'maps': [m for m in (stored.get('maps') or []) if m in ('ct', 't')],
            'map': str(stored.get('map') or ''),
            'created_at': str(stored.get('created_at') or ''),
            'created_ts': float(stored.get('created_ts') or 0),
        }
    except (TypeError, ValueError):
        return None


def save_notification(notice):
    try:
        os.makedirs(STATE_DIR, exist_ok=True)
        # Закрытое уведомление оставляем неактивным маркером, чтобы при
        # перезапуске панели уже оглашённая победа не всплыла снова.
        data = notice if notice is not None else {'active': False}
        with open(_notification_path(), 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    except OSError:
        pass


def _ensure_initial_notification():
    """При первом запуске показать уведомление для уже завершённой серии."""
    if os.path.exists(_notification_path()):
        return
    with _series_lock:
        series = load_series()
        if series_is_finished(series):
            _create_notification_locked(series)


def _create_notification_locked(series):
    """Создать уведомление о новой победе в турнире (вызывать под _series_lock)."""
    winner = series_winner(series)
    if not winner:
        return None
    notice = {
        'id': uuid.uuid4().hex,
        'active': True,
        'winner': winner,
        'name': str(series.get('name') or ''),
        'format': str(series.get('format') or 'BO3'),
        'ct': int(series.get('ct') or 0),
        't': int(series.get('t') or 0),
        'team_ct_name': str(series.get('team_ct_name') or ''),
        'team_t_name': str(series.get('team_t_name') or ''),
        'maps': [m for m in (series.get('maps') or []) if m in ('ct', 't')],
        'map': str(series.get('map') or ''),
        'created_at': time.strftime('%Y-%m-%d %H:%M:%S'),
        'created_ts': time.time(),
    }
    save_notification(notice)
    return notice


def _emit_notification(notice):
    if _clients:
        socketio.emit('series_notification', notice)


def _int_from_cvar(raw, cvar):
    try:
        return max(0, int(float(_extract_cvar(raw, cvar) or 0)))
    except (TypeError, ValueError):
        return 0


def _map_from_status(raw):
    match = re.search(r'(?m)^map\s*:\s*(\S+)', raw or '')
    return match.group(1) if match else ''


def _read_round_limits():
    raw = get_rcon().send_combined(['status', 'mp_winlimit', 'mp_maxrounds'])
    return (
        _int_from_cvar(raw, 'mp_winlimit'),
        _int_from_cvar(raw, 'mp_maxrounds'),
        _map_from_status(raw),
    )


def _current_server_map():
    raw = get_rcon().send('status')
    return _map_from_status(raw)


def _emit_series(data):
    if _clients:
        socketio.emit('series_update', data)


def _sync_match_stop(finished, force=False):
    """Включить/снять блокировку игры через SourceMod-плагин letsplay_auth."""
    with _match_lock:
        if not force and _match_state['ended'] == finished:
            return True
        if finished:
            result = get_rcon().send('sm_matchend')
        else:
            result = get_rcon().send('sm_matchresume')
        low = (result or '').lower()
        if result.startswith('Ошибка') or 'unknown command' in low:
            return False
        _match_state['ended'] = finished
        if not finished:
            try:
                data = load_series()
                if data.get('bots_enabled') and data.get('bots_per_team'):
                    _apply_bots(True, data['bots_per_team'])
            except Exception:
                pass
        return True


def _ensure_match_state():
    """Поддерживать состояние игры соответствующим текущей серии."""
    try:
        finished = series_is_finished(load_series())
        if finished and time.time() - _match_force['ts'] >= 15:
            # Периодически повторяем блокировку: на случай перезагрузки
            # SourceMod-плагина или внешней команды sm_matchresume.
            _match_force['ts'] = time.time()
            return _sync_match_stop(True, force=True)
        return _sync_match_stop(finished)
    except Exception:
        return False


def _apply_round_win(event):
    """Зачесть победу в раунде и, при достижении лимита, победу в карте."""
    side = event.get('side')
    if side not in ('ct', 't'):
        return False

    with _series_lock:
        if series_is_finished(load_series()):
            return False

    winlimit, maxrounds, current_map = _read_round_limits()
    with _series_lock:
        data = load_series()
        if series_is_finished(data):
            return False
        previous_winner = series_winner(data)
        if current_map:
            data['map'] = current_map
        data[f'round_{side}'] += 1
        data['round_winlimit'] = winlimit
        data['round_maxrounds'] = maxrounds

        rounds_ct = data['round_ct']
        rounds_t = data['round_t']
        total = rounds_ct + rounds_t
        winner = ''
        if winlimit > 0 and data[f'round_{side}'] >= winlimit:
            winner = side
        elif maxrounds > 0 and total >= maxrounds:
            if rounds_ct > rounds_t:
                winner = 'ct'
            elif rounds_t > rounds_ct:
                winner = 't'

        ended = winner or (maxrounds > 0 and total >= maxrounds)
        map_result = None
        if ended:
            if winner:
                series_winner_label = winner
                if league is not None:
                    try:
                        team_key = league.team_for_side(winner, str(data.get('map') or ''))
                    except Exception:
                        team_key = ''
                    if team_key == 'a':
                        series_winner_label = 'ct'
                    elif team_key == 'b':
                        series_winner_label = 't'
                data[series_winner_label] += 1
                data['maps'].append(series_winner_label)
                data['last_map_winner'] = series_winner_label
                map_result = {
                    'map': str(data.get('map') or ''),
                    'winner': winner,
                    'score_ct': int(rounds_ct),
                    'score_t': int(rounds_t),
                }
            data['round_ct'] = 0
            data['round_t'] = 0
        series_w = series_winner(data)
        data['winner'] = series_w
        data['finished'] = bool(series_w)
        save_series(data)
        payload = dict(data)
        new_notice = None
        if series_w and not previous_winner:
            new_notice = _create_notification_locked(payload)

    _emit_series(payload)
    if new_notice:
        _emit_notification(new_notice)
    if map_result and league is not None:
        try:
            league.on_map_end(map_result)
        except Exception:
            pass
    return bool(ended)


def _apply_bots(enabled, per_team):
    """Добавить/убрать ботов через RCON: по N ботов в CT и T."""
    try:
        per_team = max(0, min(BOTS_MAX_PER_TEAM, int(per_team)))
    except (TypeError, ValueError):
        per_team = 0
    if not enabled or per_team <= 0:
        return get_rcon().send_combined(['bot_kick', 'bot_quota 0', 'bot_join_after_player 1'])
    # bot_join_after_player 0 — боты остаются на сервере, даже если игроков нет.
    # Команды чередуем CT/T, чтобы не срабатывал лимит разницы команд.
    commands = ['bot_kick', 'bot_quota 0', 'bot_join_after_player 0']
    for _ in range(per_team):
        commands.append('bot_add_ct')
        commands.append('bot_add_t')
    return get_rcon().send_combined(commands)


def _handle_map_load(map_name):
    if not map_name:
        return
    _pending_map_end.clear()
    with _series_lock:
        data = load_series()
        data['map'] = str(map_name)
        data['round_ct'] = 0
        data['round_t'] = 0
        data['last_map_winner'] = ''
        save_series(data)
        payload = dict(data)
    _emit_series(payload)
    if league is not None:
        try:
            league.on_map_load(map_name)
        except Exception:
            pass
    if series_is_finished(payload):
        try:
            _sync_match_stop(True, force=True)
        except Exception:
            pass
    elif payload.get('bots_enabled') and payload.get('bots_per_team'):
        try:
            _apply_bots(True, payload['bots_per_team'])
        except Exception:
            pass


def _maybe_finish_map():
    if not _pending_map_end:
        return
    if series_is_finished(load_series()):
        _pending_map_end.clear()
        return
    if time.time() < float(_pending_map_end.get('due') or 0):
        return
    pending = dict(_pending_map_end)
    _pending_map_end.clear()
    current = _current_server_map()
    if not current:
        with _series_lock:
            current = load_series().get('map') or ''
    if not current or (pending.get('map') and current != pending['map']):
        return
    maps = list_mapcycle()
    if not maps:
        return
    try:
        index = maps.index(current)
        next_map = maps[(index + 1) % len(maps)]
    except ValueError:
        next_map = maps[0]
    try:
        get_rcon().send(f'changelevel {next_map}')
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Интеграция с сайтом лиги (Integration API v1)
# ---------------------------------------------------------------------------
def _league_apply_match(match_data, preserve=False):
    """Применить конфиг матча с сайта к локальной серии панели."""
    match = (match_data or {}).get('match') or {}
    teams = (match_data or {}).get('teams') or {}
    name_a = ((teams.get('a') or {}).get('name') or 'Команда A').strip()
    name_b = ((teams.get('b') or {}).get('name') or 'Команда B').strip()
    try:
        best_of = int(match.get('bestOf') or 3)
    except (TypeError, ValueError):
        best_of = 3
    fmt = f'BO{best_of}'
    if fmt not in FORMAT_TARGET:
        fmt = 'BO3'

    with _series_lock:
        data = load_series()
        data['format'] = fmt
        data['name'] = f'{name_a} vs {name_b}'[:80]
        data['team_ct_name'] = name_a[:40]
        data['team_t_name'] = name_b[:40]
        data['round_ct'] = 0
        data['round_t'] = 0
        data['last_map_winner'] = ''
        if preserve:
            maps = []
            reported = [
                m for m in ((match_data or {}).get('maps') or [])
                if isinstance(m, dict)
            ]
            reported.sort(key=lambda m: int(m.get('mapNumber') or 0))
            for item in reported:
                try:
                    score_a = int(item.get('scoreA') or 0)
                    score_b = int(item.get('scoreB') or 0)
                except (TypeError, ValueError):
                    continue
                if score_a == score_b:
                    continue
                # Слот 'ct' локальной серии — команда A, 't' — команда B.
                # Победитель карты определяется по счёту команд, а не по
                # стороне CT/T (жеребьёвка сторон может меняться от карты к карте).
                maps.append('ct' if score_a > score_b else 't')
            data['maps'] = maps
            data['ct'] = sum(1 for m in maps if m == 'ct')
            data['t'] = sum(1 for m in maps if m == 't')
            _pending_map_end.clear()
        else:
            data['ct'] = 0
            data['t'] = 0
            data['maps'] = []
            _pending_map_end.clear()
        winner = series_winner(data)
        data['winner'] = winner
        data['finished'] = bool(winner)
        save_series(data)
        payload = dict(data)
    _emit_series(payload)


def _league_sync_players(match_data, map_number=1):
    """Добавить/обновить игроков состава матча в локальном реестре входа.

    Новым игрокам генерируется уникальный пароль для !login; уже
    существующим сохраняются их пароли. Команда CT/T выставляется по
    жеребьёвке сторон для указанной карты.
    """
    teams = (match_data or {}).get('teams') or {}
    sides = {'a': 'CT', 'b': 'T'}
    for item in (match_data or {}).get('sideDraw') or []:
        if not isinstance(item, dict):
            continue
        try:
            if int(item.get('mapNumber') or 0) == int(map_number):
                side_a = str(item.get('sideA') or 'CT').upper()
                side_b = str(item.get('sideB') or 'T').upper()
                if side_a in ('CT', 'T') and side_b in ('CT', 'T') and side_a != side_b:
                    sides = {'a': side_a, 'b': side_b}
                break
        except (TypeError, ValueError):
            continue

    entries = []
    changed = False
    roster_ids = set()
    roster_names = set()
    roster_ext_keys = set()
    with _registry_lock:
        players = load_registry()
        used_passwords = {p['password'] for p in players}
        by_name = {p['name'].casefold(): p for p in players}
        by_steam = {}
        for p in players:
            steam = p.get('steamid') or ''
            key = normalize_steam64(steam) or steam.strip().casefold()
            if key:
                by_steam[key] = p

        for key in ('a', 'b'):
            team_data = teams.get(key) or {}
            side = sides.get(key) or ('CT' if key == 'a' else 'T')
            registry_team = 'ct' if side == 'CT' else 't'
            for site_player in team_data.get('players') or []:
                if not isinstance(site_player, dict):
                    continue
                nickname = _clean_registry_name(
                    site_player.get('nickname') or site_player.get('fullName') or ''
                )
                if not nickname:
                    continue
                external_id = str(site_player.get('externalId') or '').strip()[:64]
                ext_key = normalize_steam64(external_id) or external_id.casefold()
                if ext_key:
                    roster_ext_keys.add(ext_key)
                roster_names.add(nickname.casefold())
                account = by_steam.get(ext_key) if ext_key else None
                if account is None:
                    account = by_name.get(nickname.casefold())
                created = False
                if account is None:
                    password = _gen_password()
                    for _ in range(50):
                        if password not in used_passwords:
                            break
                        password = _gen_password()
                    used_passwords.add(password)
                    account = {
                        'id': uuid.uuid4().hex[:12],
                        'name': nickname,
                        'password': password,
                        'team': registry_team,
                        'steamid': external_id,
                        'enabled': True,
                    }
                    players.append(account)
                    by_name[nickname.casefold()] = account
                    if ext_key:
                        by_steam[ext_key] = account
                    changed = True
                    created = True
                else:
                    if account.get('team') != registry_team:
                        account['team'] = registry_team
                        changed = True
                    if external_id and not account.get('steamid'):
                        account['steamid'] = external_id
                        changed = True
                        if ext_key:
                            by_steam[ext_key] = account
                    if not account.get('password'):
                        password = _gen_password()
                        for _ in range(50):
                            if password not in used_passwords:
                                break
                            password = _gen_password()
                        used_passwords.add(password)
                        account['password'] = password
                        changed = True
                if account.get('id'):
                    roster_ids.add(str(account.get('id')))
                entries.append({
                    'id': account.get('id'),
                    'playerId': str(site_player.get('id') or '').strip(),
                    'name': account.get('name'),
                    'nickname': nickname,
                    'externalId': external_id,
                    'steamid': account.get('steamid') or '',
                    'team': registry_team,
                    'teamKey': key,
                    'side': side,
                    'password': account.get('password'),
                    'enabled': account.get('enabled', True),
                    'created': created,
                })

        # При старте нового матча лиги отключаем все аккаунты, которых нет
        # в составах обеих команд. Игрок, указанный в обеих командах,
        # остаётся активным. Повторные синхронизации той же карты/матча
        # не перетирают ручное включение/отключение из панели.
        match_id = str(((match_data or {}).get('match') or {}).get('id') or '')
        if match_id and (roster_ids or roster_names or roster_ext_keys):
            if get_registry_active_match_id() != match_id:
                for p in players:
                    name_key = str(p.get('name') or '').casefold()
                    steam_key = (
                        normalize_steam64(p.get('steamid'))
                        or str(p.get('steamid') or '').strip().casefold()
                    )
                    keep = bool(
                        str(p.get('id') or '') in roster_ids
                        or name_key in roster_names
                        or (steam_key and steam_key in roster_ext_keys)
                    )
                    if bool(p.get('enabled', True)) != keep:
                        p['enabled'] = keep
                        changed = True
                set_registry_active_match_id(match_id)

        if changed:
            save_registry(players)

    if changed:
        _reload_auth_plugin()
    return entries


league = LeagueIntegration(
    STATE_DIR,
    get_series=load_series,
    apply_match=_league_apply_match,
    get_map_stats=lambda: log_watcher.map_leaderboard(),
    get_registry=load_registry,
    sync_players=_league_sync_players,
)


def _emit_league():
    if _clients:
        socketio.emit('league_update', league.public_state())


def _league_error_response(exc):
    status = getattr(exc, 'status', 0) or 0
    if status and 400 <= status < 500:
        return jsonify({'ok': False, 'error': exc.message}), status
    return jsonify({'ok': False, 'error': exc.message}), 502


# ---------------------------------------------------------------------------
# Аутентификация
# ---------------------------------------------------------------------------
@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        if request.form.get('password', '') == WEB_PASSWORD:
            session['logged_in'] = True
            flash('Успешный вход', 'success')
            return redirect(url_for('index'))
        flash('Неверный пароль', 'error')
    return render_template('login.html')


@app.route('/logout')
def logout():
    session.pop('logged_in', None)
    flash('Вы вышли из системы', 'info')
    return redirect(url_for('login'))


# ---------------------------------------------------------------------------
# Страницы
# ---------------------------------------------------------------------------
@app.route('/')
@login_required
def index():
    series = load_series()
    return render_template(
        'index.html',
        match_settings=SETTINGS_SCHEMA['match'],
        server_settings=SETTINGS_SCHEMA['server'],
        maps=list_maps(),
        mapcycle=list_mapcycle(),
        configs=MATCH_CONFIGS,
        series=series,
        series_target=FORMAT_TARGET.get(series.get('format'), 2),
        formats=list(FORMAT_TARGET.keys()),
        web_port=WEB_PORT,
        rcon_port=RCON_PORT,
        welcome=load_welcome(),
        sourcemod=sourcemod_available(),
        auth_plugin=auth_plugin_available(),
        notification=load_notification(),
    )


# ---------------------------------------------------------------------------
# API
# ---------------------------------------------------------------------------
@app.route('/api/status')
@login_required
def api_status():
    return jsonify(fetch_status())


@app.route('/api/settings', methods=['GET'])
@login_required
def api_settings_get():
    return jsonify(get_settings(force=request.args.get('force') == '1'))


@app.route('/api/settings', methods=['POST'])
@login_required
def api_settings_post():
    payload = request.get_json(silent=True) or request.form.to_dict()
    cmds = []
    applied = {}
    new_rcon_password = None

    for group in SETTINGS_SCHEMA.values():
        for item in group:
            cvar = item['cvar']
            if cvar not in payload:
                continue
            value = _sanitize(item, payload[cvar])
            if value is None:
                continue
            if cvar == 'rcon_password' and not value:
                continue
            cmds.append(f'{cvar} "{value}"' if cvar in TEXT_CVARS else f'{cvar} {value}')
            applied[cvar] = value
            if cvar == 'rcon_password':
                new_rcon_password = value

    if not cmds:
        return jsonify({'ok': False, 'error': 'Нет изменений'}), 400

    results = get_rcon().send_combined(cmds)
    if not results.startswith('Ошибка'):
        if new_rcon_password:
            _runtime['rcon_password'] = new_rcon_password
        save_panel_settings(applied)
    get_settings(force=True)
    return jsonify({'ok': True, 'applied': cmds, 'results': [results] if results else []})


@app.route('/api/command', methods=['POST'])
@login_required
def api_command():
    cmd = (request.get_json(silent=True) or request.form).get('command', '').strip()
    if not cmd:
        return jsonify({'ok': False, 'error': 'Пустая команда'}), 400
    result = get_rcon().send(cmd)
    return jsonify({'ok': True, 'result': result})


@app.route('/api/maps')
@login_required
def api_maps():
    return jsonify({'maps': list_maps(), 'mapcycle': list_mapcycle()})


@app.route('/api/map', methods=['POST'])
@login_required
def api_map():
    payload = request.get_json(silent=True) or request.form
    map_name = payload.get('map', '').strip()
    if map_name not in list_maps():
        return jsonify({'ok': False, 'error': 'Неизвестная карта'}), 400
    result = get_rcon().send(f'changelevel {map_name}')
    return jsonify({'ok': True, 'result': result, 'map': map_name})


@app.route('/api/config', methods=['POST'])
@login_required
def api_config():
    payload = request.get_json(silent=True) or request.form
    name = payload.get('config', '').strip()
    if name not in MATCH_CONFIGS:
        return jsonify({'ok': False, 'error': 'Неизвестный конфиг'}), 400
    result = get_rcon().send(f'exec {name}.cfg')
    current = get_settings(force=True)
    if not result.startswith('Ошибка'):
        save_panel_settings({
            cvar: current.get(cvar)
            for cvar in PERSIST_CVARS
            if current.get(cvar) not in (None, '')
        })
    return jsonify({'ok': True, 'result': result, 'config': name})


@app.route('/api/say', methods=['POST'])
@login_required
def api_say():
    payload = request.get_json(silent=True) or request.form
    message = payload.get('message', '').replace('\n', ' ').strip()
    if not message:
        return jsonify({'ok': False, 'error': 'Пустое сообщение'}), 400
    result = get_rcon().send(f'say {message}')
    return jsonify({'ok': True, 'result': result})


@app.route('/api/events')
@login_required
def api_events():
    return jsonify(events_payload())


@app.route('/api/events/reset', methods=['POST'])
@login_required
def api_events_reset():
    log_watcher.reset()
    payload = events_payload()
    socketio.emit('events_update', payload)
    return jsonify({'ok': True, **payload})


@app.route('/api/welcome', methods=['GET', 'POST'])
@login_required
def api_welcome():
    if request.method == 'GET':
        return jsonify({
            'ok': True,
            'config': load_welcome(),
            'sourcemod': sourcemod_available(),
        })

    payload = request.get_json(silent=True) or request.form
    config = load_welcome(force=True)
    if 'enabled' in payload:
        config['enabled'] = str(payload['enabled']) in ('1', 'true', 'on', 'yes', 'True')
    if 'motd_enabled' in payload:
        config['motd_enabled'] = str(payload['motd_enabled']) in ('1', 'true', 'on', 'yes', 'True')
    if 'message' in payload:
        config['message'] = str(payload['message']).replace('\n', ' ').strip()[:200]
    if 'motd' in payload:
        config['motd'] = str(payload['motd']).strip()[:2000]

    config = save_welcome(config)
    return jsonify({
        'ok': True,
        'config': config,
        'sourcemod': sourcemod_available(),
    })


@app.route('/api/registry', methods=['GET'])
@login_required
def api_registry_get():
    return jsonify({
        'ok': True,
        'players': load_registry(),
        'auth_plugin': auth_plugin_available(),
        'require_auth': get_auth_require(),
        'password_length': get_password_length(),
        'password_min_length': PASSWORD_MIN_LENGTH,
        'password_max_length': PASSWORD_MAX_LENGTH,
    })


@app.route('/api/registry/password-length', methods=['POST'])
@login_required
def api_registry_password_length():
    payload = request.get_json(silent=True) or request.form
    raw = payload.get('password_length')
    try:
        length = int(raw)
    except (TypeError, ValueError):
        return jsonify({'ok': False, 'error': 'Укажите целое число символов'}), 400
    if not (PASSWORD_MIN_LENGTH <= length <= PASSWORD_MAX_LENGTH):
        return jsonify({
            'ok': False,
            'error': f'Длина пароля: от {PASSWORD_MIN_LENGTH} до {PASSWORD_MAX_LENGTH} символов',
        }), 400
    length = set_password_length(length)
    return jsonify({
        'ok': True,
        'password_length': length,
        'password_min_length': PASSWORD_MIN_LENGTH,
        'password_max_length': PASSWORD_MAX_LENGTH,
    })


@app.route('/api/registry/require', methods=['POST'])
@login_required
def api_registry_require():
    payload = request.get_json(silent=True) or request.form
    raw = str(payload.get('require', '')).strip().lower()
    if raw not in ('0', '1', 'false', 'true', 'off', 'on'):
        return jsonify({'ok': False, 'error': 'Требуется значение 0 или 1'}), 400
    value = '1' if raw in ('1', 'true', 'on') else '0'
    if not auth_plugin_available():
        return jsonify({
            'ok': False,
            'error': 'Плагин входа не установлен. Пересоберите образ: ./stop.sh && ./start.sh',
        }), 400
    try:
        result = get_rcon().send(f'letsplay_auth_require {value}')
    except Exception as e:
        return jsonify({'ok': False, 'error': f'Нет связи с сервером: {e}'}), 400
    if 'Unknown command' in result or result.startswith('Ошибка'):
        return jsonify({'ok': False, 'error': 'Не удалось применить настройку: ' + result}), 400
    return jsonify({'ok': True, 'require_auth': value == '1', 'result': result})


@app.route('/api/registry/enabled', methods=['POST'])
@login_required
def api_registry_enabled():
    payload = request.get_json(silent=True) or request.form
    entry_id = str(payload.get('id') or '').strip()
    if not entry_id:
        return jsonify({'ok': False, 'error': 'Не указан id игрока'}), 400
    raw = payload.get('enabled')
    if isinstance(raw, bool):
        enabled = raw
    else:
        value = str(raw if raw is not None else '').strip().lower()
        if value in ('1', 'true', 'on', 'yes'):
            enabled = True
        elif value in ('0', 'false', 'off', 'no'):
            enabled = False
        else:
            return jsonify({'ok': False, 'error': 'Требуется значение enabled: true/false'}), 400

    with _registry_lock:
        players = load_registry()
        target = next((p for p in players if p['id'] == entry_id), None)
        if target is None:
            return jsonify({'ok': False, 'error': 'Игрок не найден'}), 404
        target['enabled'] = enabled
        save_registry(players)

    _reload_auth_plugin()
    return jsonify({
        'ok': True,
        'player': target,
        'players': players,
        'auth_plugin': auth_plugin_available(),
    })


@app.route('/api/registry/add', methods=['POST'])
@login_required
def api_registry_add():
    payload = request.get_json(silent=True) or request.form
    name = _clean_registry_name(payload.get('name'))
    if not name:
        return jsonify({'ok': False, 'error': 'Укажите имя игрока'}), 400

    team = str(payload.get('team') or 'spec').strip().lower()
    if team not in REGISTRY_TEAMS:
        return jsonify({'ok': False, 'error': 'Команда должна быть ct, t или spec'}), 400

    raw_password = str(payload.get('password') or '').strip()
    if raw_password:
        password = _clean_password(raw_password)
        if not password:
            return jsonify({'ok': False, 'error': 'Пароль: 3–64 символа без пробелов'}), 400
    else:
        password = _gen_password()

    steamid = re.sub(r'[\s\x00-\x1f]', '', str(payload.get('steamid') or ''))[:64]

    with _registry_lock:
        players = load_registry()
        if any(p['password'] == password for p in players):
            return jsonify({'ok': False, 'error': 'Такой пароль уже занят'}), 400
        if any(p['name'].lower() == name.lower() for p in players):
            return jsonify({'ok': False, 'error': 'Игрок с таким именем уже зарегистрирован'}), 400
        player = {
            'id': uuid.uuid4().hex[:12],
            'name': name,
            'password': password,
            'team': team,
            'steamid': steamid,
            'enabled': True,
        }
        players.append(player)
        save_registry(players)

    _reload_auth_plugin()
    return jsonify({
        'ok': True,
        'player': player,
        'players': players,
        'auth_plugin': auth_plugin_available(),
    })


@app.route('/api/registry/password', methods=['POST'])
@login_required
def api_registry_password():
    payload = request.get_json(silent=True) or request.form
    entry_id = str(payload.get('id') or '').strip()
    if not entry_id:
        return jsonify({'ok': False, 'error': 'Не указан id игрока'}), 400

    raw_password = str(payload.get('password') or '').strip()
    generated = not raw_password
    if raw_password:
        password = _clean_password(raw_password)
        if not password:
            return jsonify({'ok': False, 'error': 'Пароль: 3–64 символа без пробелов'}), 400
    else:
        password = ''

    with _registry_lock:
        players = load_registry()
        target = next((p for p in players if p['id'] == entry_id), None)
        if target is None:
            return jsonify({'ok': False, 'error': 'Игрок не найден'}), 404
        if generated:
            for _ in range(50):
                password = _gen_password()
                if not any(p['password'] == password for p in players):
                    break
        elif any(p['id'] != entry_id and p['password'] == password for p in players):
            return jsonify({'ok': False, 'error': 'Такой пароль уже занят'}), 400
        target['password'] = password
        save_registry(players)

    _reload_auth_plugin()
    try:
        if league is not None:
            league.sync_active_roster()
            _emit_league()
    except Exception:
        pass
    return jsonify({
        'ok': True,
        'player': target,
        'players': players,
        'auth_plugin': auth_plugin_available(),
    })


@app.route('/api/registry/delete', methods=['POST'])
@login_required
def api_registry_delete():
    payload = request.get_json(silent=True) or request.form
    entry_id = str(payload.get('id') or '').strip()
    if not entry_id:
        return jsonify({'ok': False, 'error': 'Не указан id игрока'}), 400

    with _registry_lock:
        players = load_registry()
        remaining = [p for p in players if p['id'] != entry_id]
        if len(remaining) == len(players):
            return jsonify({'ok': False, 'error': 'Игрок не найден'}), 404
        save_registry(remaining)

    _reload_auth_plugin()
    return jsonify({
        'ok': True,
        'players': remaining,
        'auth_plugin': auth_plugin_available(),
    })


@app.route('/api/player/rename', methods=['POST'])
@login_required
def api_player_rename():
    payload = request.get_json(silent=True) or request.form
    userid = str(payload.get('userid', '')).strip()
    name = str(payload.get('name', ''))
    name = re.sub(r'[\x00-\x1f\x7f"]', ' ', name).strip()[:32]
    if not userid.isdigit():
        return jsonify({'ok': False, 'error': 'Некорректный userid'}), 400
    if not name:
        return jsonify({'ok': False, 'error': 'Пустое имя'}), 400
    if not sourcemod_available():
        return jsonify({
            'ok': False,
            'error': 'Переименование требует SourceMod. Пересоберите образ: ./stop.sh && ./start.sh',
        }), 400

    result = get_rcon().send(f'sm_rename #{userid} "{name}"')
    if 'Unknown command' in result:
        return jsonify({
            'ok': False,
            'error': 'SourceMod загружен не полностью: команда sm_rename недоступна',
        }), 400
    return jsonify({'ok': True, 'result': result, 'name': name})


@app.route('/api/player/team', methods=['POST'])
@login_required
def api_player_team():
    payload = request.get_json(silent=True) or request.form
    userid = str(payload.get('userid', '')).strip()
    team = str(payload.get('team', '')).strip().lower()
    if not userid.isdigit():
        return jsonify({'ok': False, 'error': 'Некорректный userid'}), 400
    if team not in ('ct', 't', 'spec', 'spectate'):
        return jsonify({'ok': False, 'error': 'Команда должна быть ct, t или spec'}), 400
    if not sourcemod_available():
        return jsonify({
            'ok': False,
            'error': 'Смена команды требует SourceMod. Пересоберите образ: ./stop.sh && ./start.sh',
        }), 400

    team = 'spec' if team == 'spectate' else team
    result = get_rcon().send(f'sm_kteam #{userid} {team}')
    if 'Unknown command' in result:
        # На случай, если стоит другой плагин смены команды.
        result = get_rcon().send(f'sm_switchteam #{userid} {team}')
    if 'Unknown command' in result:
        return jsonify({
            'ok': False,
            'error': 'Плагин sm_kteam не загружен. Проверьте addons/sourcemod/plugins/letsplay_team.smx',
        }), 400
    return jsonify({'ok': True, 'result': result, 'team': team})



@app.route('/api/player/kick', methods=['POST'])
@login_required
def api_kick():
    payload = request.get_json(silent=True) or request.form
    userid = str(payload.get('userid', '')).strip()
    if not userid.isdigit():
        return jsonify({'ok': False, 'error': 'Некорректный userid'}), 400
    result = get_rcon().send(f'kickid {userid}')
    return jsonify({'ok': True, 'result': result})


@app.route('/api/player/ban', methods=['POST'])
@login_required
def api_ban():
    payload = request.get_json(silent=True) or request.form
    userid = str(payload.get('userid', '')).strip()
    minutes = str(payload.get('minutes', '0')).strip()
    if not userid.isdigit():
        return jsonify({'ok': False, 'error': 'Некорректный userid'}), 400
    if not minutes.isdigit():
        minutes = '0'
    result = get_rcon().send(f'banid {minutes} #{userid} kick')
    get_rcon().send('writeid')
    return jsonify({'ok': True, 'results': [result] if result else []})


@app.route('/api/restart', methods=['POST'])
@login_required
def api_restart():
    payload = request.get_json(silent=True) or request.form
    kind = payload.get('kind', 'round')
    cmds = ['mp_restartgame 1']
    if kind == 'match':
        cmds = ['mp_restartgame 1']
    results = get_rcon().send_combined(cmds)
    return jsonify({'ok': True, 'results': [results] if results else []})


@app.route('/api/series', methods=['GET', 'POST'])
@login_required
def api_series():
    if request.method == 'GET':
        return jsonify(load_series())
    payload = request.get_json(silent=True) or {}
    with _series_lock:
        data = load_series()
        was_finished = bool(data.get('finished'))
        previous_winner = series_winner(data)
        if payload.get('add_map') and was_finished:
            return jsonify({
                'ok': False,
                'error': 'Серия уже завершена. Сбросьте серию, чтобы начать новую.',
            }), 400
        if payload.get('format') in FORMAT_TARGET:
            data['format'] = payload['format']
        if 'name' in payload:
            data['name'] = str(payload['name'])[:80]
        for side in ('ct', 't'):
            if side in payload:
                try:
                    data[side] = max(0, int(payload[side]))
                except (TypeError, ValueError):
                    pass
        if payload.get('reset'):
            data['ct'] = 0
            data['t'] = 0
            data['maps'] = []
            data['round_ct'] = 0
            data['round_t'] = 0
            data['last_map_winner'] = ''
            data['team_ct_name'] = ''
            data['team_t_name'] = ''
            _pending_map_end.clear()
        if payload.get('add_map'):
            side = payload['add_map']
            if side in ('ct', 't'):
                data[side] = int(data.get(side, 0)) + 1
                data.setdefault('maps', []).append(side)
        winner = series_winner(data)
        data['winner'] = winner
        data['finished'] = bool(winner)
        save_series(data)
        result = dict(data)
        now_finished = bool(winner)
        new_notice = None
        if winner and not previous_winner:
            new_notice = _create_notification_locked(result)

    if new_notice:
        _emit_notification(new_notice)
    if now_finished:
        _sync_match_stop(True)
    elif was_finished:
        _sync_match_stop(False)
        current = result.get('map') or _current_server_map()
        if current:
            try:
                get_rcon().send(f'changelevel {current}')
            except Exception:
                pass
    _emit_series(result)
    return jsonify(result)


@app.route('/api/series/notification', methods=['GET'])
@login_required
def api_series_notification():
    return jsonify({'ok': True, 'notification': load_notification()})


@app.route('/api/series/notification/ack', methods=['POST'])
@login_required
def api_series_notification_ack():
    payload = request.get_json(silent=True) or {}
    notice_id = str(payload.get('id') or '')
    with _series_lock:
        notice = load_notification()
        if notice is None:
            return jsonify({'ok': True, 'closed': True, 'notification': None})
        if notice_id and notice['id'] != notice_id:
            return jsonify({
                'ok': True,
                'closed': False,
                'notification': notice,
            })
        save_notification(None)
    _emit_notification(None)
    return jsonify({'ok': True, 'closed': True, 'notification': None})


@app.route('/api/series/bots', methods=['POST'])
@login_required
def api_series_bots():
    payload = request.get_json(silent=True) or {}
    enabled = str(payload.get('enabled')).lower() in ('1', 'true', 'on', 'yes')
    try:
        per_team = int(payload.get('per_team', 0))
    except (TypeError, ValueError):
        per_team = 0
    per_team = max(0, min(BOTS_MAX_PER_TEAM, per_team))
    if enabled and per_team <= 0:
        return jsonify({'ok': False, 'error': 'Укажите количество ботов в команде (1–5)'}), 400
    with _series_lock:
        data = load_series()
        data['bots_enabled'] = enabled
        data['bots_per_team'] = per_team
        save_series(data)
        series = dict(data)
    result = _apply_bots(enabled, per_team)
    if isinstance(result, str) and result.startswith('Ошибка'):
        return jsonify({'ok': False, 'error': result}), 502
    _emit_series(series)
    return jsonify({'ok': True, 'series': series, 'result': result[:1000]})


# ---------------------------------------------------------------------------
# API интеграции с сайтом лиги
# ---------------------------------------------------------------------------
@app.route('/api/league', methods=['GET'])
@login_required
def api_league_get():
    return jsonify(league.public_state())


@app.route('/api/league/config', methods=['POST'])
@login_required
def api_league_config():
    payload = request.get_json(silent=True) or request.form
    updates = {}
    for key in ('enabled', 'auto_claim', 'auto_apply_match'):
        if key in payload:
            updates[key] = str(payload.get(key)).strip().lower() in ('1', 'true', 'on', 'yes')
    for key in ('api_url', 'token'):
        if key in payload:
            updates[key] = payload.get(key)
    for key in ('poll_seconds', 'heartbeat_seconds'):
        if key in payload:
            updates[key] = payload.get(key)
    league.set_config(updates)
    _emit_league()
    return jsonify({'ok': True, 'league': league.public_state()})


@app.route('/api/league/test', methods=['POST'])
@login_required
def api_league_test():
    try:
        league.test_connection()
    except LeagueError as exc:
        _emit_league()
        return _league_error_response(exc)
    _emit_league()
    return jsonify({'ok': True, 'league': league.public_state()})


@app.route('/api/league/ready', methods=['POST'])
@login_required
def api_league_ready():
    try:
        state = league.get_ready_matches()
    except LeagueError as exc:
        _emit_league()
        return _league_error_response(exc)
    _emit_league()
    return jsonify(state)


@app.route('/api/league/refresh', methods=['POST'])
@login_required
def api_league_refresh():
    try:
        state = league.refresh_now()
    except LeagueError as exc:
        _emit_league()
        return _league_error_response(exc)
    _emit_league()
    return jsonify(state)


@app.route('/api/league/claim', methods=['POST'])
@login_required
def api_league_claim():
    payload = request.get_json(silent=True) or request.form
    match_id = str(payload.get('match_id') or payload.get('matchId') or '').strip()
    if not match_id:
        return jsonify({'ok': False, 'error': 'Не указан матч'}), 400
    try:
        state = league.claim_match(match_id)
    except LeagueError as exc:
        _emit_league()
        return _league_error_response(exc)
    _emit_league()
    return jsonify(state)


@app.route('/api/league/heartbeat', methods=['POST'])
@login_required
def api_league_heartbeat():
    try:
        league.heartbeat(reason='manual')
    except LeagueError as exc:
        _emit_league()
        return _league_error_response(exc)
    _emit_league()
    return jsonify(league.public_state())


@app.route('/api/league/release', methods=['POST'])
@login_required
def api_league_release():
    try:
        state = league.release_match()
    except LeagueError as exc:
        _emit_league()
        return _league_error_response(exc)
    _emit_league()
    return jsonify(state)


@app.route('/api/league/players/sync', methods=['POST'])
@login_required
def api_league_players_sync():
    try:
        state = league.sync_active_roster()
    except Exception as exc:
        return jsonify({'ok': False, 'error': str(exc)}), 500
    _emit_league()
    return jsonify(state)


@app.route('/api/league/queue/retry', methods=['POST'])
@login_required
def api_league_queue_retry():
    payload = request.get_json(silent=True) or request.form
    item_id = str(payload.get('id') or '').strip() or None
    league.retry_queue(item_id)
    try:
        league.tick(force=True)
    except Exception:
        pass
    _emit_league()
    return jsonify(league.public_state())


@app.route('/api/league/queue/discard', methods=['POST'])
@login_required
def api_league_queue_discard():
    payload = request.get_json(silent=True) or request.form
    item_id = str(payload.get('id') or '').strip()
    if not item_id:
        return jsonify({'ok': False, 'error': 'Не указан элемент очереди'}), 400
    league.discard_queue(item_id)
    _emit_league()
    return jsonify(league.public_state())


# ---------------------------------------------------------------------------
# Socket.IO
# ---------------------------------------------------------------------------
@socketio.on('connect')
def on_connect():
    if not session.get('logged_in'):
        return False
    _clients.add(request.sid)
    emit('status_update', fetch_status())
    emit('series_update', load_series())
    emit('series_notification', load_notification())
    emit('events_update', events_payload())
    emit('league_update', league.public_state())


@socketio.on('disconnect')
def on_disconnect():
    _clients.discard(request.sid)


@socketio.on('request_status')
def on_request_status():
    if not session.get('logged_in'):
        return
    emit('status_update', fetch_status())


@socketio.on('request_settings')
def on_request_settings():
    if not session.get('logged_in'):
        return
    emit('settings_update', get_settings())


@socketio.on('request_events')
def on_request_events():
    if not session.get('logged_in'):
        return
    emit('events_update', events_payload())


def status_loop():
    while True:
        socketio.sleep(4)
        if not _clients:
            continue
        try:
            data = fetch_status()
        except Exception:
            data = {'online': False, 'players': []}
        socketio.emit('status_update', data)


def league_loop():
    while True:
        socketio.sleep(2)
        try:
            if league.tick() and _clients:
                socketio.emit('league_update', league.public_state())
        except Exception as exc:
            try:
                league.log('error', f'Ошибка фонового цикла интеграции: {exc}')
            except Exception:
                pass


def log_loop():
    while True:
        socketio.sleep(1)
        try:
            new_events = log_watcher.scan()
        except Exception:
            new_events = []

        for event in new_events:
            if event.get('type') == 'disconnect':
                _welcome_sent.pop(str(event.get('uid') or ''), None)
            if not event.get('replay'):
                if event.get('type') == 'map_load':
                    _handle_map_load(event.get('map'))
                elif event.get('type') == 'round_win':
                    ended = _apply_round_win(event)
                    if ended:
                        series = load_series()
                        if series_is_finished(series):
                            _pending_map_end.clear()
                        else:
                            current_map = series.get('map') or ''
                            if not current_map:
                                current_map = _current_server_map()
                            _pending_map_end.clear()
                            _pending_map_end.update({
                                'due': time.time() + 6,
                                'map': current_map,
                            })
            maybe_welcome(event)

        _maybe_finish_map()
        _ensure_match_state()

        if new_events and _clients:
            socketio.emit('events_update', events_payload())


# MOTD синхронизируем при старте панели
try:
    _write_motd(load_welcome())
except Exception:
    pass

# Если серия уже завершена до появления уведомлений — создаём его один раз
try:
    _ensure_initial_notification()
except Exception:
    pass

# Реестр игроков синхронизируем в конфиг SourceMod-плагина
try:
    sync_auth_config()
except Exception:
    pass

# Если панель перезапустилась во время активного матча лиги — применяем
# состав матча к реестру (в т.ч. отключаем игроков прошлых матчей).
try:
    if league is not None and league.state.get('active_match'):
        league.sync_active_roster()
except Exception:
    pass

# Сохранённые настройки панели применяем при каждой загрузке карты через panel.cfg
try:
    _saved_settings = load_saved_settings()
    if _saved_settings:
        write_panel_cfg(_saved_settings)
except Exception:
    pass

socketio.start_background_task(status_loop)
socketio.start_background_task(log_loop)
socketio.start_background_task(league_loop)


if __name__ == '__main__':
    socketio.run(app, host='0.0.0.0', port=WEB_PORT, allow_unsafe_werkzeug=True)
