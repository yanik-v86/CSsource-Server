"""Интеграция игрового сервера с сайтом лиги (Integration API v1).

Модуль не зависит от Flask: он принимает callback'и для чтения локальной
серии/статистики и применения конфига матча, а всё взаимодействие с сайтом
делает через стандартный urllib. Состояние (конфиг, активный матч, очередь
отчётов о картах и журнал) хранится в JSON-файле в STATE_DIR, поэтому
переотправка карт переживает перезапуск панели.
"""

import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid


DEFAULT_API_URL = 'http://localhost:3000/api/integration/v1'
LOG_LIMIT = 120

DEFAULT_CONFIG = {
    'enabled': True,
    'api_url': DEFAULT_API_URL,
    'token': '',
    'auto_claim': True,
    'auto_apply_match': True,
    'poll_seconds': 5,
    'heartbeat_seconds': 30,
}


class LeagueError(Exception):
    """Ошибка запроса к Integration API."""

    def __init__(self, status, message):
        super().__init__(message)
        self.status = int(status or 0)
        self.message = str(message or 'Ошибка запроса')


def _as_int(value, default=0):
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return default


def normalize_steam64(value):
    """Привести SteamID64 / STEAM_X:Y:Z / [U:1:Z] к SteamID64."""
    raw = str(value or '').strip()
    if not raw:
        return ''
    if re.fullmatch(r'7656119\d{10}', raw):
        return raw
    m = re.fullmatch(r'STEAM_[0-5]:([01]):(\d+)', raw, re.I)
    if m:
        y, z = int(m.group(1)), int(m.group(2))
        return str(76561197960265728 + z * 2 + y)
    m = re.fullmatch(r'\[?U:1:(\d+)\]?', raw, re.I)
    if m:
        return str(76561197960265728 + int(m.group(1)))
    return ''


def _team_side_label(team):
    value = str(team or '').strip().upper()
    if value == 'CT':
        return 'CT'
    if value in ('TERRORIST', 'T'):
        return 'T'
    return ''


class LeagueIntegration:
    """Фоновый клиент Integration API для одного игрового сервера."""

    def __init__(self, state_dir, get_series=None, apply_match=None,
                 get_map_stats=None, get_registry=None, sync_players=None):
        self.state_dir = state_dir
        self.path = os.path.join(state_dir, 'league.json')
        self.get_series = get_series or (lambda: {})
        self.apply_match = apply_match or (lambda match, preserve=False: None)
        self.get_map_stats = get_map_stats or (lambda: [])
        self.get_registry = get_registry or (lambda: [])
        self.sync_players = sync_players or (lambda match_data, map_number=1: [])

        self._lock = threading.RLock()
        self._op_lock = threading.RLock()
        self._changed = False
        self._last_poll = 0.0
        self._last_heartbeat = 0.0
        self._last_mine = 0.0
        self._last_ok_poll = 0.0

        self.state = self._load_state()

    # ------------------------------------------------------------------
    # Состояние
    # ------------------------------------------------------------------
    def _default_state(self):
        config = dict(DEFAULT_CONFIG)
        env_url = os.environ.get('LEAGUE_API_URL')
        env_token = os.environ.get('LEAGUE_API_TOKEN')
        if env_url:
            config['api_url'] = env_url
        if env_token:
            config['token'] = env_token
        return {
            'config': config,
            'connected': False,
            'me': None,
            'active_match': None,
            'last_match': None,
            'current_map': None,
            'ready_matches': [],
            'queue': [],
            'log': [],
            'last_error': '',
            'last_sync': 0,
            'last_heartbeat': 0,
            'local_match_id': None,
            'roster_accounts': [],
            'roster_match_id': None,
        }

    def _load_state(self):
        state = self._default_state()
        try:
            with open(self.path, encoding='utf-8') as f:
                stored = json.load(f)
        except (OSError, ValueError):
            stored = None
        if isinstance(stored, dict):
            cfg = stored.get('config') if isinstance(stored.get('config'), dict) else {}
            for key, value in cfg.items():
                if key in state['config']:
                    state['config'][key] = value
            for key in ('connected', 'me', 'active_match', 'last_match',
                        'current_map', 'ready_matches', 'queue', 'log',
                        'last_error', 'last_sync', 'last_heartbeat',
                        'local_match_id', 'roster_accounts', 'roster_match_id'):
                if key in stored:
                    state[key] = stored[key]
            if not isinstance(state['config'].get('poll_seconds'), (int, float)):
                state['config']['poll_seconds'] = DEFAULT_CONFIG['poll_seconds']
            if not isinstance(state['config'].get('heartbeat_seconds'), (int, float)):
                state['config']['heartbeat_seconds'] = DEFAULT_CONFIG['heartbeat_seconds']
            if not isinstance(state['ready_matches'], list):
                state['ready_matches'] = []
            if not isinstance(state['queue'], list):
                state['queue'] = []
            if not isinstance(state['log'], list):
                state['log'] = []
            if not isinstance(state['roster_accounts'], list):
                state['roster_accounts'] = []
        self._alive = False
        return state

    def _save_locked(self):
        try:
            os.makedirs(self.state_dir, exist_ok=True)
            tmp = self.path + '.tmp'
            with open(tmp, 'w', encoding='utf-8') as f:
                json.dump(self.state, f, ensure_ascii=False, indent=2)
            os.replace(tmp, self.path)
        except OSError:
            pass

    def _touch_locked(self):
        self._changed = True

    def _log_locked(self, level, text):
        self.state['log'].append({
            'ts': time.time(),
            'time': time.strftime('%H:%M:%S'),
            'level': str(level or 'info'),
            'text': str(text or ''),
        })
        self.state['log'] = self.state['log'][-LOG_LIMIT:]
        self._touch_locked()

    def log(self, level, text):
        with self._lock:
            self._log_locked(level, text)
            self._save_locked()

    def config(self):
        with self._lock:
            return dict(self.state['config'])

    def set_config(self, updates):
        with self._lock:
            cfg = self.state['config']
            if 'enabled' in updates:
                cfg['enabled'] = bool(updates['enabled'])
            if 'auto_claim' in updates:
                cfg['auto_claim'] = bool(updates['auto_claim'])
            if 'auto_apply_match' in updates:
                cfg['auto_apply_match'] = bool(updates['auto_apply_match'])
            if 'api_url' in updates:
                url = str(updates['api_url'] or '').strip().rstrip('/')
                cfg['api_url'] = url or DEFAULT_API_URL
            if 'token' in updates:
                cfg['token'] = str(updates['token'] or '').strip()
            if 'poll_seconds' in updates:
                try:
                    cfg['poll_seconds'] = max(2, min(120, int(updates['poll_seconds'])))
                except (TypeError, ValueError):
                    pass
            if 'heartbeat_seconds' in updates:
                try:
                    cfg['heartbeat_seconds'] = max(5, min(600, int(updates['heartbeat_seconds'])))
                except (TypeError, ValueError):
                    pass
            self.state['connected'] = False
            self.state['me'] = None
            self.state['last_error'] = ''
            self._last_poll = 0.0
            self._last_mine = 0.0
            self._log_locked('info', 'Настройки интеграции сохранены')
            self._save_locked()
            self._changed = True
            return dict(cfg)

    # ------------------------------------------------------------------
    # HTTP-клиент
    # ------------------------------------------------------------------
    def _request(self, method, path, body=None):
        with self._lock:
            cfg = dict(self.state['config'])
        url = str(cfg.get('api_url') or DEFAULT_API_URL).rstrip('/') + path
        token = str(cfg.get('token') or '').strip()
        if not token:
            raise LeagueError(401, 'Не задан токен API')

        data = None
        headers = {
            'Authorization': 'Bearer ' + token,
            'Accept': 'application/json',
        }
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode('utf-8')
            headers['Content-Type'] = 'application/json'

        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                raw = resp.read().decode('utf-8', 'replace')
                status = resp.status
        except urllib.error.HTTPError as exc:
            raw = ''
            try:
                raw = exc.read().decode('utf-8', 'replace')
            except Exception:
                pass
            message = ''
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    message = parsed.get('error') or parsed.get('message') or ''
            except ValueError:
                message = raw.strip()
            raise LeagueError(exc.code, message or f'HTTP {exc.code}')
        except urllib.error.URLError as exc:
            raise LeagueError(0, f'Нет связи с сайтом: {exc.reason}')
        except OSError as exc:
            raise LeagueError(0, f'Нет связи с сайтом: {exc}')

        if not raw.strip():
            return {}
        try:
            return json.loads(raw)
        except ValueError:
            if 200 <= status < 300:
                return {}
            raise LeagueError(status, raw.strip()[:200] or f'HTTP {status}')

    def _remember_error(self, error):
        status = error.status if isinstance(error, LeagueError) else 0
        message = error.message if isinstance(error, LeagueError) else str(error)
        with self._lock:
            marker = f'{status}:{message}'
            if self.state.get('last_error') != marker:
                self.state['last_error'] = marker
                self._log_locked('error', message)
                if status in (0, 401, 403):
                    self.state['connected'] = False
                self._save_locked()

    def _remember_ok(self):
        with self._lock:
            if not self.state.get('connected') or self.state.get('last_error'):
                self._touch_locked()
            self.state['connected'] = True
            self.state['last_error'] = ''
            self.state['last_sync'] = time.time()

    # ------------------------------------------------------------------
    # Публичные операции API
    # ------------------------------------------------------------------
    def me(self, log_result=True):
        try:
            result = self._request('GET', '/me')
        except LeagueError as exc:
            self._remember_error(exc)
            raise
        client = result.get('client') if isinstance(result, dict) else result
        with self._lock:
            self.state['me'] = client or {}
            self.state['connected'] = True
            self.state['last_error'] = ''
            self.state['last_sync'] = time.time()
            if log_result:
                name = (client or {}).get('name') or '—'
                self._log_locked('ok', f'Подключение проверено: {name}')
            self._save_locked()
            self._changed = True
        return client or {}

    def test_connection(self):
        return self.me(log_result=True)

    def list_matches(self, status='ready'):
        try:
            result = self._request('GET', '/matches?' + urllib.parse.urlencode({'status': status}))
        except LeagueError as exc:
            self._remember_error(exc)
            raise
        self._remember_ok()
        matches = result.get('matches') if isinstance(result, dict) else result
        return matches if isinstance(matches, list) else []

    def get_match(self, match_id):
        try:
            result = self._request('GET', f'/matches/{urllib.parse.quote(str(match_id))}')
        except LeagueError as exc:
            self._remember_error(exc)
            raise
        self._remember_ok()
        return result

    def claim_match(self, match_id):
        with self._op_lock:
            match_id = str(match_id or '').strip()
            if not match_id:
                raise LeagueError(422, 'Не указан матч')
            try:
                result = self._request('POST', f'/matches/{urllib.parse.quote(match_id)}/claim')
            except LeagueError as exc:
                self._remember_error(exc)
                raise
            self._remember_ok()
            self._activate_match(result, recovered=False)
            return self.public_state()

    def heartbeat(self, reason='manual'):
        with self._op_lock:
            with self._lock:
                active = self.state.get('active_match')
                match_id = ((active or {}).get('match') or {}).get('id')
            if not match_id:
                raise LeagueError(409, 'Нет активного матча')
            try:
                result = self._request(
                    'POST', f'/matches/{urllib.parse.quote(str(match_id))}/heartbeat'
                )
            except LeagueError as exc:
                self._remember_error(exc)
                raise
            self._remember_ok()
            with self._lock:
                self.state['last_heartbeat'] = time.time()
                self._last_heartbeat = time.time()
                if reason == 'manual':
                    self._log_locked('info', 'Heartbeat отправлен')
                    self.state['last_error'] = ''
                    self._changed = True
                # Ответ heartbeat может содержать только краткие поля —
                # полный конфиг активного матча не затираем.
                self._save_locked()
            return True

    def release_match(self):
        with self._op_lock:
            with self._lock:
                active = self.state.get('active_match')
                match_id = ((active or {}).get('match') or {}).get('id')
            if not match_id:
                raise LeagueError(409, 'Нет активного матча')
            try:
                self._request(
                    'POST', f'/matches/{urllib.parse.quote(str(match_id))}/release'
                )
            except LeagueError as exc:
                self._remember_error(exc)
                raise
            self._remember_ok()
            with self._lock:
                self.state['active_match'] = None
                self.state['current_map'] = None
                self.state['local_match_id'] = None
                self.state['roster_accounts'] = []
                self.state['roster_match_id'] = None
                self._log_locked('info', 'Матч освобождён от сервера')
                self._save_locked()
                self._changed = True
            return self.public_state()

    # ------------------------------------------------------------------
    # Игроки матча в локальном реестре (вход по паролю в игре)
    # ------------------------------------------------------------------
    def _sync_roster(self, match_data, map_number=1):
        try:
            accounts = self.sync_players(match_data, map_number) or []
        except Exception as exc:
            self.log('error', f'Не удалось добавить игроков матча в реестр: {exc}')
            return []
        if isinstance(accounts, list):
            return accounts
        return []

    def sync_active_roster(self):
        """Пересинхронизировать игроков активного матча с локальным реестром."""
        with self._op_lock:
            with self._lock:
                active = self.state.get('active_match')
                map_number = _as_int((self.state.get('current_map') or {}).get('mapNumber'), 1) or 1
            if not active:
                return self.public_state()
            accounts = self._sync_roster(active, map_number)
            with self._lock:
                changed = (
                    self.state.get('roster_accounts') != accounts
                    or self.state.get('roster_match_id')
                    != str(((active or {}).get('match') or {}).get('id') or '')
                )
                self.state['roster_accounts'] = accounts
                self.state['roster_match_id'] = str(((active or {}).get('match') or {}).get('id') or '')
                if changed:
                    self._log_locked('info', f'Игроки матча синхронизированы с реестром: {len(accounts)}')
                    self._changed = True
                self._save_locked()
            return self.public_state()

    # ------------------------------------------------------------------
    # Активация / восстановление матча
    # ------------------------------------------------------------------
    def _activate_match(self, match_data, recovered=False):
        if not isinstance(match_data, dict) or not match_data.get('match'):
            raise LeagueError(500, 'Сайт вернул некорректный конфиг матча')
        match = match_data.get('match') or {}
        match_id = str(match.get('id') or '')
        with self._lock:
            prev_local_id = self.state.get('local_match_id')
        if self.state['config'].get('auto_apply_match'):
            try:
                self.apply_match(match_data, preserve=bool(recovered and prev_local_id == match_id))
            except Exception as exc:
                self.log('error', f'Не удалось применить матч к серии: {exc}')
        with self._lock:
            self.state['active_match'] = match_data
            self.state['local_match_id'] = match_id
            self.state['last_error'] = ''
            self.state['last_sync'] = time.time()
            # Убираем из очереди уже принятые сайтом карты? Они безопасно
            # переотправляются, но если это точный дубль — лучше оставить
            # на случай, если предыдущая отправка оборвалась до ответа.
            current_map = self.state.get('current_map')
            if not current_map or self._match_finished(match_data):
                if self._match_finished(match_data):
                    self.state['current_map'] = None
                else:
                    self.state['current_map'] = self._new_current_map(
                        match_data, self._local_map_name()
                    )
            map_number = _as_int((self.state.get('current_map') or {}).get('mapNumber'), 1) or 1
        accounts = self._sync_roster(match_data, map_number)
        with self._lock:
            self.state['roster_accounts'] = accounts
            self.state['roster_match_id'] = match_id
            if recovered:
                self._log_locked(
                    'info',
                    f"Матч восстановлен: {(match_data.get('tournament') or {}).get('name', '')} · "
                    f"{(match_data.get('teams') or {}).get('a', {}).get('name', 'A')} vs "
                    f"{(match_data.get('teams') or {}).get('b', {}).get('name', 'B')}",
                )
            else:
                self._log_locked(
                    'ok',
                    f"Матч забран: {(match_data.get('tournament') or {}).get('name', '')} · "
                    f"{(match_data.get('teams') or {}).get('a', {}).get('name', 'A')} vs "
                    f"{(match_data.get('teams') or {}).get('b', {}).get('name', 'B')} "
                    f"(Bo{match.get('bestOf', '?')})",
                )
            self.state['last_heartbeat'] = time.time()
            self._last_heartbeat = time.time()
            self._save_locked()
            self._changed = True

    @staticmethod
    def _match_finished(match_data):
        if not isinstance(match_data, dict):
            return False
        series = match_data.get('series') or {}
        if series.get('finished'):
            return True
        match = match_data.get('match') or {}
        return str(match.get('status') or '').upper() in ('FINISHED', 'COMPLETED')

    def _local_map_name(self):
        try:
            series = self.get_series() or {}
            return str(series.get('map') or '')
        except Exception:
            return ''

    def _new_current_map(self, match_data, map_name=''):
        match = match_data.get('match') or {}
        max_maps = _as_int(match.get('maxMaps') or match.get('bestOf'), 1) or 1
        used = set()
        for item in match_data.get('maps') or []:
            if isinstance(item, dict):
                n = _as_int(item.get('mapNumber'), 0)
                if n:
                    used.add(n)
        with self._lock:
            for item in self.state.get('queue') or []:
                if item.get('matchId') == match.get('id'):
                    n = _as_int(item.get('mapNumber'), 0)
                    if n:
                        used.add(n)
        map_number = None
        for n in range(1, max_maps + 1):
            if n not in used:
                map_number = n
                break
        if map_number is None:
            map_number = max_maps
        sides = self._side_draw_for(match_data, map_number)
        return {
            'mapNumber': map_number,
            'mapName': str(map_name or ''),
            'sideA': sides[0],
            'sideB': sides[1],
            'startedAt': time.time(),
        }

    @staticmethod
    def _side_draw_for(match_data, map_number):
        for item in (match_data or {}).get('sideDraw') or []:
            if not isinstance(item, dict):
                continue
            if _as_int(item.get('mapNumber'), 0) == int(map_number):
                side_a = str(item.get('sideA') or 'CT').upper()
                side_b = str(item.get('sideB') or 'T').upper()
                if side_a not in ('CT', 'T') or side_b not in ('CT', 'T'):
                    side_a, side_b = 'CT', 'T'
                if side_a == side_b:
                    side_b = 'T' if side_a == 'CT' else 'CT'
                return side_a, side_b
        return 'CT', 'T'

    # ------------------------------------------------------------------
    # События локального сервера
    # ------------------------------------------------------------------
    def on_map_load(self, map_name):
        """Вызывается, когда CS:S загрузил карту."""
        map_name = str(map_name or '').strip()
        with self._lock:
            active = self.state.get('active_match')
            if not active or self._match_finished(active):
                return
            current = self.state.get('current_map')
            if not current:
                self.state['current_map'] = self._new_current_map(active, map_name)
            else:
                current['mapName'] = map_name
                current['startedAt'] = time.time()
            map_number = _as_int((self.state.get('current_map') or {}).get('mapNumber'), 1) or 1
            self._log_locked('info', f'Карта сервера: {map_name or "—"}')
            self._save_locked()
            self._changed = True
        # Обновляем команды CT/T у игроков матча по жеребьёвке новой карты.
        accounts = self._sync_roster(active, map_number)
        with self._lock:
            self.state['roster_accounts'] = accounts
            self.state['roster_match_id'] = str(((active or {}).get('match') or {}).get('id') or '')
            self._save_locked()

    def _active_map_context_locked(self, active, map_name=''):
        """Текущая карта матча лиги: номер, стороны команд A/B (под self._lock)."""
        current = self.state.get('current_map')
        if not current:
            current = self._new_current_map(active, map_name)
        map_number = _as_int(current.get('mapNumber'), 1) or 1
        sides = self._side_draw_for(active, map_number)
        side_a = str(current.get('sideA') or sides[0]).upper()
        side_b = str(current.get('sideB') or sides[1]).upper()
        if side_a not in ('CT', 'T'):
            side_a = sides[0]
        if side_b not in ('CT', 'T') or side_b == side_a:
            side_b = 'T' if side_a == 'CT' else 'CT'
        return current, map_number, side_a, side_b

    def team_for_side(self, winner_side, map_name=''):
        """Определить команду матча лиги ('a'|'b') по победившей стороне карты.

        Нужна локальной серии: на разных картах жеребьёвка сторон может
        меняться, поэтому 'ct'/'t' в логе — это сторона, а не команда A/B.
        Возвращает '' если активного матча лиги нет.
        """
        side = str(winner_side or '').lower()
        if side not in ('ct', 't'):
            return ''
        with self._lock:
            active = self.state.get('active_match')
            if not active or self._match_finished(active):
                return ''
            _, _, side_a, _ = self._active_map_context_locked(active, map_name)
            winner_is_a = (side == 'ct' and side_a == 'CT') or (side == 't' and side_a == 'T')
            return 'a' if winner_is_a else 'b'

    def on_map_end(self, result):
        """Вызывается после завершения карты по логам CS:S.

        result = {'map': str, 'winner': 'ct'|'t', 'score_ct': int, 'score_t': int}
        """
        result = result or {}
        winner_side = str(result.get('winner') or '').lower()
        score_ct = _as_int(result.get('score_ct'), 0)
        score_t = _as_int(result.get('score_t'), 0)
        if winner_side not in ('ct', 't') or score_ct == score_t:
            self.log('error', 'Карта завершилась без победителя — результат не отправлен')
            return False

        with self._lock:
            active = self.state.get('active_match')
            if not active or self._match_finished(active):
                self._log_locked('warn', 'Карта завершена, но активного матча лиги нет')
                self._save_locked()
                return False

            match = active.get('match') or {}
            match_id = str(match.get('id') or '')
            current, map_number, side_a, side_b = self._active_map_context_locked(
                active, result.get('map') or ''
            )
            if side_a == 'CT':
                score_a, score_b = score_ct, score_t
            else:
                score_a, score_b = score_t, score_ct
            map_name = str(result.get('map') or current.get('mapName') or '')

            # Защита от повторной постановки той же карты в очередь.
            for item in self.state.get('queue') or []:
                if item.get('matchId') == match_id and _as_int(item.get('mapNumber'), 0) == map_number:
                    self._log_locked('warn', f'Карта {map_number} уже есть в очереди отправки')
                    self._save_locked()
                    return False

            try:
                map_stats = self.get_map_stats() or []
            except Exception:
                map_stats = []
            players = self._build_players(active, map_stats, side_a, side_b)
            payload = {
                'mapName': map_name,
                'scoreA': int(score_a),
                'scoreB': int(score_b),
                'sideA': side_a,
                'sideB': side_b,
                'players': players,
            }
            item = {
                'id': uuid.uuid4().hex,
                'matchId': match_id,
                'mapNumber': map_number,
                'payload': payload,
                'created_at': time.time(),
                'attempts': 0,
                'last_error': '',
                'blocked': False,
            }
            self.state['queue'].append(item)
            self.state['current_map'] = None
            teams = active.get('teams') or {}
            name_a = (teams.get('a') or {}).get('name') or 'A'
            name_b = (teams.get('b') or {}).get('name') or 'B'
            self._log_locked(
                'info',
                f'Карта {map_number} ({map_name or "—"}) готова к отправке: '
                f'{name_a} {score_a}:{score_b} {name_b}',
            )
            self._save_locked()
            self._changed = True
            return True

    @staticmethod
    def _identity_key(value):
        """Ключ для сравнения externalId/SteamID (SteamID64, SteamID2 или произвольный ID)."""
        raw = str(value or '').strip()
        if not raw:
            return ''
        return normalize_steam64(raw) or raw.casefold()

    def _build_players(self, match_data, map_stats, side_a, side_b):
        """Сопоставить игроков из логов с составом матча.

        По актуальному API игрока в отчёте можно указать через playerId,
        externalId или nickname. Предпочитаем стабильный playerId с сайта,
        а для игроков без SteamID/игрового аккаунта это единственный
        надёжный способ (никнейм может совпадать у двух игроков).
        """
        teams = match_data.get('teams') or {}
        roster = []
        for team_key, team_side in (('a', side_a), ('b', side_b)):
            team = teams.get(team_key) or {}
            for p in team.get('players') or []:
                if not isinstance(p, dict):
                    continue
                ext = '' if p.get('externalId') is None else str(p.get('externalId')).strip()
                roster.append({
                    'index': len(roster),
                    'side': team_key,
                    'teamSide': team_side,
                    'playerId': str(p.get('id') or '').strip(),
                    'externalId': ext,
                    'extKey': self._identity_key(ext),
                    'nickname': str(p.get('nickname') or '').strip(),
                    'fullName': str(p.get('fullName') or '').strip(),
                })
        if not roster or not map_stats:
            return []

        registry_by_name = {}
        try:
            for entry in self.get_registry() or []:
                if not isinstance(entry, dict):
                    continue
                name = str(entry.get('name') or '').strip().casefold()
                steam_key = self._identity_key(entry.get('steamid'))
                if name and steam_key:
                    registry_by_name[name] = steam_key
        except Exception:
            pass

        totals = {}
        for stat in map_stats:
            if not isinstance(stat, dict):
                continue
            steam_key = self._identity_key(stat.get('steam'))
            name = str(stat.get('name') or '').strip()
            name_key = name.casefold()
            stat_side = _team_side_label(stat.get('team'))
            candidates = []
            if steam_key:
                candidates = [p for p in roster if p['extKey'] and p['extKey'] == steam_key]
            if not candidates and name_key in registry_by_name:
                reg_key = registry_by_name[name_key]
                candidates = [p for p in roster if p['extKey'] and p['extKey'] == reg_key]
            if not candidates and name_key:
                candidates = [
                    p for p in roster
                    if (p['nickname'] and p['nickname'].casefold() == name_key)
                    or (p['fullName'] and p['fullName'].casefold() == name_key)
                ]
            if len(candidates) > 1 and stat_side:
                filtered = [p for p in candidates if p['teamSide'] == stat_side]
                if filtered:
                    candidates = filtered
            if not candidates:
                continue
            target = candidates[0]
            ident = {}
            if target['playerId']:
                ident['playerId'] = target['playerId']
            elif target['externalId']:
                ident['externalId'] = target['externalId']
            else:
                ident['nickname'] = target['nickname']
            entry = totals.setdefault(target['index'], {
                **ident,
                'kills': 0,
                'deaths': 0,
                'assists': 0,
                'mvp': 0,
            })
            entry['kills'] += _as_int(stat.get('kills'), 0)
            entry['deaths'] += _as_int(stat.get('deaths'), 0)

        return [totals[k] for k in sorted(totals)]

    # ------------------------------------------------------------------
    # Очередь отправки карт
    # ------------------------------------------------------------------
    def _process_queue(self):
        while True:
            with self._lock:
                item = None
                for candidate in self.state.get('queue') or []:
                    if not candidate.get('blocked'):
                        item = dict(candidate)
                        break
                if item is None:
                    return

            match_id = str(item.get('matchId') or '')
            map_number = _as_int(item.get('mapNumber'), 0)
            payload = item.get('payload') or {}
            try:
                result = self._request(
                    'POST',
                    f'/matches/{urllib.parse.quote(match_id)}/maps/{map_number}',
                    body=payload,
                )
            except LeagueError as exc:
                with self._lock:
                    for q in self.state.get('queue') or []:
                        if q.get('id') == item.get('id'):
                            q['attempts'] = _as_int(q.get('attempts'), 0) + 1
                            q['last_error'] = f'{exc.status}:{exc.message}' if exc.status else exc.message
                            # Ошибки валидации/конфликта не исправить повтором.
                            if exc.status in (404, 409, 422):
                                q['blocked'] = True
                            break
                    self.state['last_error'] = f'{exc.status}:{exc.message}' if exc.status else exc.message
                    self._log_locked(
                        'error',
                        f'Не удалось отправить карту {map_number}: {exc.message}',
                    )
                    self._save_locked()
                    self._changed = True
                if exc.status and exc.status >= 400:
                    # Для 401/403/404/409/422 ждём действий администратора
                    # или следующего опроса; сетевые/5xx повторим на следующем тике.
                    if exc.status in (401, 403):
                        with self._lock:
                            self.state['connected'] = False
                        return
                    if exc.status in (404, 409, 422):
                        continue
                    return
                return

            self._remember_ok()
            with self._lock:
                self.state['queue'] = [
                    q for q in (self.state.get('queue') or [])
                    if q.get('id') != item.get('id')
                ]
                series = result.get('series') or {}
                self._log_locked(
                    'ok',
                    f'Карта {map_number} принята сайтом'
                    + (f' (серия {series.get("mapsWonA")}:{series.get("mapsWonB")})'
                       if series else ''),
                )
                active = self.state.get('active_match')
                active_id = str(((active or {}).get('match') or {}).get('id') or '')
                if active_id == match_id and isinstance(result, dict) and result.get('match'):
                    if self._match_finished(result):
                        self.state['last_match'] = result
                        self.state['active_match'] = None
                        self.state['current_map'] = None
                        self._log_locked('ok', 'Матч завершён и результат отправлен на сайт')
                    else:
                        self.state['active_match'] = result
                elif self._match_finished(result):
                    self.state['last_match'] = result
                self._save_locked()
                self._changed = True

    def retry_queue(self, item_id=None):
        with self._lock:
            for q in self.state.get('queue') or []:
                if item_id is None or q.get('id') == item_id:
                    q['blocked'] = False
                    q['last_error'] = ''
            self._log_locked('info', 'Повтор отправки очереди разрешён')
            self._save_locked()
            self._changed = True

    def discard_queue(self, item_id):
        with self._lock:
            before = len(self.state.get('queue') or [])
            self.state['queue'] = [
                q for q in (self.state.get('queue') or [])
                if q.get('id') != item_id
            ]
            if len(self.state.get('queue')) != before:
                self._log_locked('warn', 'Отчёт о карте удалён из очереди')
                self._save_locked()
                self._changed = True
                return True
        return False

    # ------------------------------------------------------------------
    # Фоновый тик
    # ------------------------------------------------------------------
    def tick(self, force=False):
        """Один шаг фонового цикла. Возвращает True, если состояние изменилось."""
        with self._lock:
            cfg = dict(self.state['config'])
        if not cfg.get('enabled') or not str(cfg.get('token') or '').strip():
            return False

        self._changed = False
        with self._op_lock:
            # 0. Один раз получаем имя сервера/игры для панели.
            with self._lock:
                need_me = not self.state.get('me')
            if need_me:
                try:
                    self.me(log_result=False)
                except Exception:
                    pass

            # 1. Дослать очередь карт.
            try:
                self._process_queue()
            except Exception as exc:
                self._remember_error(exc)

            with self._lock:
                active = self.state.get('active_match')
                need_roster_sync = bool(
                    active and (
                        self.state.get('roster_match_id') != str(((active or {}).get('match') or {}).get('id') or '')
                        or not isinstance(self.state.get('roster_accounts'), list)
                    )
                )
            if need_roster_sync:
                self.sync_active_roster()
            # 2. Heartbeat по активному матчу.
            if active:
                hb_interval = float(cfg.get('heartbeat_seconds') or 30)
                if force or time.time() - self._last_heartbeat >= hb_interval:
                    try:
                        self.heartbeat(reason='auto')
                    except Exception:
                        pass

            now = time.time()
            poll_interval = float(cfg.get('poll_seconds') or 5)
            if force or now - self._last_poll >= poll_interval:
                self._last_poll = now
                self._poll(force=force)
            elif active:
                # Пока идёт матч, иногда проверяем, не освободил ли его админ.
                if now - self._last_mine >= 20:
                    self._last_mine = now
                    self._recover_mine(silent=True)

        with self._lock:
            changed = self._changed
            self._changed = False
            return changed

    def _poll(self, force=False):
        with self._lock:
            active = self.state.get('active_match')
            cfg = dict(self.state['config'])
        if not active:
            # Сначала ищем матч, уже закреплённый за этим сервером (после рестарта).
            if force or time.time() - self._last_mine >= 15:
                self._last_mine = time.time()
                if self._recover_mine():
                    return
            try:
                ready = self.list_matches('ready')
            except LeagueError:
                return
            self._set_ready_matches(ready)
            if not ready:
                return
            with self._lock:
                still_no_active = self.state.get('active_match') is None
            if not still_no_active or not cfg.get('auto_claim'):
                return
            try:
                series = self.get_series() or {}
            except Exception:
                series = {}
            if series.get('finished'):
                # Завершённую серию не сбрасываем автоматически: администратор
                # сам решает, когда начинать следующий матч.
                return
            target = ready[0]
            match_id = target.get('id')
            if not match_id:
                return
            try:
                self.claim_match(match_id)
                with self._lock:
                    self.state['ready_matches'] = [
                        m for m in self.state.get('ready_matches') or []
                        if m.get('id') != match_id
                    ]
                    self._save_locked()
            except LeagueError:
                pass
        else:
            # Обновим список готовых для панели, но не трогаем активный матч.
            try:
                ready = self.list_matches('ready')
                self._set_ready_matches(ready)
            except LeagueError:
                pass

    def _recover_mine(self, silent=False):
        try:
            mine = self.list_matches('mine')
        except LeagueError:
            return False
        with self._lock:
            active_id = str(((self.state.get('active_match') or {}).get('match') or {}).get('id') or '')
        mine_ids = [str(m.get('id') or '') for m in mine if isinstance(m, dict)]
        if active_id and active_id not in mine_ids:
            # Матч освобождён/завершён администратором на сайте.
            with self._lock:
                self.state['active_match'] = None
                self.state['current_map'] = None
                self.state['local_match_id'] = None
                self._log_locked('warn', 'Активный матч больше не закреплён за сервером')
                self._save_locked()
                self._changed = True
            active_id = ''
        if not mine:
            return False
        target = mine[0]
        match_id = str(target.get('id') or '')
        if match_id and active_id == match_id:
            return False
        try:
            full = self.get_match(match_id)
        except LeagueError:
            return False
        try:
            self._activate_match(full, recovered=True)
        except LeagueError:
            return False
        return True

    def _set_ready_matches(self, matches):
        summary = []
        for m in matches or []:
            if not isinstance(m, dict):
                continue
            summary.append({
                'id': m.get('id'),
                'status': m.get('status'),
                'round': m.get('round'),
                'roundLabel': m.get('roundLabel'),
                'bestOf': m.get('bestOf'),
                'mapsToWin': m.get('mapsToWin'),
                'tournament': m.get('tournament') or {},
                'teams': m.get('teams') or {},
                'sideDraw': m.get('sideDraw') or [],
                'series': m.get('series') or {},
            })
        with self._lock:
            old_ids = [m.get('id') for m in self.state.get('ready_matches') or [] if isinstance(m, dict)]
            new_ids = [m.get('id') for m in summary]
            self.state['ready_matches'] = summary
            if old_ids != new_ids:
                self._log_locked('info', f'Готовых матчей: {len(summary)}')
                self._changed = True
                self._save_locked()

    def get_ready_matches(self):
        """Принудительно обновить список готовых матчей для панели."""
        with self._op_lock:
            try:
                matches = self.list_matches('ready')
            except LeagueError as exc:
                raise
            self._set_ready_matches(matches)
            return self.public_state()

    def refresh_now(self):
        """Полный принудительный цикл (кнопка «Обновить»)."""
        with self._op_lock:
            self._last_poll = 0
            self._last_mine = 0
            self._last_heartbeat = 0
        self.tick(force=True)
        return self.public_state()

    # ------------------------------------------------------------------
    # Состояние для панели
    # ------------------------------------------------------------------
    def public_state(self):
        with self._lock:
            cfg = dict(self.state.get('config') or {})
            return {
                'ok': True,
                'config': cfg,
                'connected': bool(self.state.get('connected')),
                'me': self.state.get('me'),
                'active_match': self.state.get('active_match'),
                'last_match': self.state.get('last_match'),
                'current_map': self.state.get('current_map'),
                'ready_matches': list(self.state.get('ready_matches') or []),
                'queue': list(self.state.get('queue') or []),
                'roster_accounts': list(self.state.get('roster_accounts') or []),
                'log': list(self.state.get('log') or [])[-80:],
                'last_error': self.state.get('last_error') or '',
                'last_sync': self.state.get('last_sync') or 0,
                'last_heartbeat': self.state.get('last_heartbeat') or 0,
            }
