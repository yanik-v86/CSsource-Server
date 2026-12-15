import json
import html
import os
import re
import threading
import time
from functools import wraps

from flask import (
    Flask, render_template, request, redirect, url_for,
    session, flash, jsonify,
)
from flask_socketio import SocketIO, emit

from rcon import RCON
from status_parser import parse_status, parse_users
from log_events import LogWatcher

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATE_DIR = os.environ.get('STATE_DIR', os.path.join(BASE_DIR, 'state'))
CSTRIKE_DIR = os.environ.get('CSTRIKE_DIR', '/home/csserver/css-server/cstrike')
MAPS_DIR = os.environ.get('MAPS_DIR', os.path.join(CSTRIKE_DIR, 'maps'))
CFG_DIR = os.environ.get('CFG_DIR', os.path.join(CSTRIKE_DIR, 'cfg'))
LOGS_DIR = os.environ.get('LOGS_DIR', os.path.join(CSTRIKE_DIR, 'logs'))
MOTD_PATH = os.path.join(CSTRIKE_DIR, 'motd.txt')
STATS_PATH = os.path.join(STATE_DIR, 'stats.json')
SOURCEMOD_DIR = os.path.join(CSTRIKE_DIR, 'addons', 'sourcemod')

app = Flask(__name__)
app.secret_key = os.environ.get('WEB_SECRET_KEY', 'css-kiberone-secret-change-me')
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE='Lax',
)

socketio = SocketIO(app, cors_allowed_origins='*', async_mode='threading')

RCON_HOST = os.environ.get('RCON_HOST', '127.0.0.1')
RCON_PORT = int(os.environ.get('RCON_PORT', '27015'))
RCON_PASSWORD = os.environ.get('RCON_PASSWORD', 'kiberone_css_rcon_2026')
WEB_PASSWORD = os.environ.get('WEB_PASSWORD', 'css_admin_2026')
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

_clients = set()

# ---------------------------------------------------------------------------
# Killfeed / события / приветствие
# ---------------------------------------------------------------------------
log_watcher = LogWatcher(LOGS_DIR, state_path=STATS_PATH)

WELCOME_DEFAULT = {
    'enabled': True,
    'message': 'Добро пожаловать, {name}! Желаем удачной игры.',
    'motd_enabled': True,
    'motd': 'Добро пожаловать на турнирный сервер KIBERONE.\n'
            'Выберите команду и дождитесь начала раунда.',
}

_welcome_lock = threading.Lock()
_welcome_cache = None
_welcome_sent = {}


def sourcemod_available() -> bool:
    """Установлен ли SourceMod и наш плагин управления командами."""
    return (
        os.path.isfile(os.path.join(SOURCEMOD_DIR, 'bin', 'sourcemod.2.css.so'))
        and os.path.isfile(os.path.join(SOURCEMOD_DIR, 'plugins', 'kiberone_team.smx'))
    )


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


def _write_motd(config):
    """Сгенерировать cstrike/motd.txt — экран приветствия в игре."""
    title = 'KIBERONE · CS:S'
    body = ''
    if config.get('motd_enabled'):
        text = str(config.get('motd') or '').strip()
        if text:
            body = '<div class="msg">' + '<br>'.join(
                html.escape(line) for line in text.splitlines()
            ) + '</div>'
    page = f"""<!DOCTYPE html>
<html lang="ru">
<head>
<meta charset="utf-8">
<title>{title}</title>
<style>
  html, body {{ margin: 0; padding: 0; background: #0b0f15; color: #e9f0f8;
    font-family: Arial, Helvetica, sans-serif; }}
  .wrap {{ max-width: 780px; margin: 0 auto; padding: 34px 28px; }}
  .logo {{ display: inline-block; color: #ffb020; font-weight: 800;
    letter-spacing: .14em; font-size: 13px; border: 1px solid #33465c;
    border-radius: 6px; padding: 5px 10px; margin-bottom: 18px; }}
  h1 {{ margin: 0 0 6px; font-size: 30px; color: #ffb020; letter-spacing: .04em; }}
  .sub {{ color: #8595a9; font-size: 13px; letter-spacing: .18em;
    text-transform: uppercase; margin-bottom: 26px; }}
  .msg {{ font-size: 17px; line-height: 1.65; background: #111823;
    border: 1px solid #1f2b3a; border-left: 4px solid #ffb020;
    border-radius: 8px; padding: 20px 22px; }}
  .hint {{ margin-top: 22px; color: #8595a9; font-size: 13px; }}
  code {{ color: #ffb020; }}
</style>
</head>
<body>
  <div class="wrap">
    <div class="logo">KIBERONE</div>
    <h1>{title}</h1>
    <div class="sub">Counter-Strike: Source · LAN</div>
    {body}
    <div class="hint">Подключение: <code>connect IP:27015</code></div>
  </div>
</body>
</html>
"""
    try:
        with open(MOTD_PATH, 'w', encoding='utf-8') as f:
            f.write(page)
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
SERIES_DEFAULT = {'name': '', 'format': 'BO3', 'ct': 0, 't': 0, 'maps': []}
FORMAT_TARGET = {'BO1': 1, 'BO3': 2, 'BO5': 3, 'BO7': 4}


def _series_path():
    return os.path.join(STATE_DIR, 'tournament.json')


def load_series():
    data = dict(SERIES_DEFAULT)
    try:
        with open(_series_path(), encoding='utf-8') as f:
            stored = json.load(f)
        for key in SERIES_DEFAULT:
            if key in stored:
                data[key] = stored[key]
    except (OSError, ValueError):
        pass
    if data.get('format') not in FORMAT_TARGET:
        data['format'] = 'BO3'
    return data


def save_series(data):
    try:
        os.makedirs(STATE_DIR, exist_ok=True)
        with open(_series_path(), 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    except OSError:
        pass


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
    return render_template(
        'index.html',
        match_settings=SETTINGS_SCHEMA['match'],
        server_settings=SETTINGS_SCHEMA['server'],
        maps=list_maps(),
        mapcycle=list_mapcycle(),
        configs=MATCH_CONFIGS,
        series=load_series(),
        formats=list(FORMAT_TARGET.keys()),
        web_port=WEB_PORT,
        rcon_port=RCON_PORT,
        welcome=load_welcome(),
        sourcemod=sourcemod_available(),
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
            if cvar == 'rcon_password':
                new_rcon_password = value

    if not cmds:
        return jsonify({'ok': False, 'error': 'Нет изменений'}), 400

    results = get_rcon().send_combined(cmds)
    if new_rcon_password and not results.startswith('Ошибка'):
        _runtime['rcon_password'] = new_rcon_password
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
    get_settings(force=True)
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
            'error': 'Плагин sm_kteam не загружен. Проверьте addons/sourcemod/plugins/kiberone_team.smx',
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
    data = load_series()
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
    if payload.get('add_map'):
        side = payload['add_map']
        if side in ('ct', 't'):
            data[side] = int(data.get(side, 0)) + 1
            data.setdefault('maps', []).append(side)
    save_series(data)
    return jsonify(data)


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
    emit('events_update', events_payload())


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
            maybe_welcome(event)

        if new_events and _clients:
            socketio.emit('events_update', events_payload())


# MOTD синхронизируем при старте панели
try:
    _write_motd(load_welcome())
except Exception:
    pass

socketio.start_background_task(status_loop)
socketio.start_background_task(log_loop)


if __name__ == '__main__':
    socketio.run(app, host='0.0.0.0', port=WEB_PORT, allow_unsafe_werkzeug=True)
