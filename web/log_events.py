"""Разбор логов Counter-Strike: Source для админ-панели.

CS:S пишет события в ``cstrike/logs/lMMDDNNN.log``:

    L 12/15/2026 - 20:15:33: "Killer<2><STEAM_ID_LAN><CT>" killed \
"Victim<3><STEAM_ID_LAN><TERRORIST>" with "ak47"

Модуль читает новые строки логов (в том числе после ротации файлов),
хранит последние события, ведёт статистику киллов и отдаёт всё это
веб-панели. Логика не зависит от Flask/Socket.IO — её можно тестировать
отдельно.
"""

import json
import os
import re
import threading
import time
from collections import deque

MAX_EVENTS = 400
EVENT_SEED_LINES = 300

TEAM_SHORT = {
    'CT': 'CT',
    'TERRORIST': 'T',
    'T': 'T',
    'Unassigned': '—',
    'SPECTATOR': 'SPEC',
    'SPEC': 'SPEC',
    '': '—',
}


def team_class(team):
    """CSS-класс для команды игрока."""
    value = (team or '').upper()
    if value == 'CT':
        return 'ct'
    if value in ('TERRORIST', 'T'):
        return 't'
    if value in ('SPECTATOR', 'SPEC'):
        return 'spec'
    return ''


def team_label(team):
    value = (team or '').strip()
    return TEAM_SHORT.get(value, TEAM_SHORT.get(value.upper(), value or '—'))


# ---------------------------------------------------------------------------
# Регулярные выражения для строк лога
# ---------------------------------------------------------------------------
_LINE_RE = re.compile(r'^L\s+(\d{2}/\d{2}/\d{4})\s+-\s+(\d{2}:\d{2}:\d{2}):\s?(.*)$')

_KILL_RE = re.compile(
    r'^"(.+?)<(\d+)><([^>]*)><([^>]*)>" killed '
    r'"(.+?)<(\d+)><([^>]*)><([^>]*)>" with "(.*)"$'
)

_SUICIDE_RE = re.compile(
    r'^"(.+?)<(\d+)><([^>]*)><([^>]*)>" committed suicide with "(.*)"$'
)

_CONNECT_RE = re.compile(
    r'^"(.+?)<(\d+)><([^>]*)><([^>]*)>" connected, address "(.*)"$'
)

_ENTER_RE = re.compile(
    r'^"(.+?)<(\d+)><([^>]*)><([^>]*)>" entered the game$'
)

_DISCONNECT_RE = re.compile(
    r'^"(.+?)<(\d+)><([^>]*)><([^>]*)>" disconnected \(reason "(.*)"\)$'
)

_JOIN_RE = re.compile(
    r'^"(.+?)<(\d+)><([^>]*)><([^>]*)>" joined team "(.*)"$'
)

_NAME_RE = re.compile(
    r'^"(.+?)<(\d+)><([^>]*)><([^>]*)>" changed name to "(.*)"$'
)

_SAY_RE = re.compile(
    r'^"(.+?)<(\d+)><([^>]*)><([^>]*)>" say(?:_team)? "(.*)"$'
)

# Итог раунда: Team "TERRORIST" triggered "Target_Bombed" (CT "0") (T "0")
_TEAM_TRIGGER_RE = re.compile(
    r'^Team "(CT|TERRORIST)" triggered "([^"]+)" \(CT "(-?\d+)"\) \(T "(-?\d+)"\)$'
)

# Загрузка новой карты (первая строка нового лог-файла).
_LOAD_MAP_RE = re.compile(r'^Loading map "([^"]+)"$')


class LogWatcher:
    """Хвост логов CS:S: события, команды игроков и статистика убийств."""

    def __init__(self, logs_dir, state_path=None, save_interval=5.0):
        self.logs_dir = logs_dir
        self.state_path = state_path
        self.save_interval = save_interval

        self.events = deque(maxlen=MAX_EVENTS)
        self.stats = {}
        # Статистика только текущей карты (сбрасывается при загрузке карты).
        # Используется интеграцией с сайтом лиги для отчётов по картам.
        self.map_stats = {}
        self.teams = {}

        self._lock = threading.RLock()
        self._offsets = {}
        self._partial = {}
        self._next_id = 1
        self._dirty = False
        self._last_save = 0.0
        self._initialized = False
        self._has_state = self._load_state()

    # ------------------------------------------------------------------
    # Состояние (переживает перезапуск веб-панели)
    # ------------------------------------------------------------------
    def _load_state(self):
        if not self.state_path:
            return False
        try:
            with open(self.state_path, encoding='utf-8') as f:
                data = json.load(f)
        except (OSError, ValueError):
            return False
        if not isinstance(data, dict):
            return False

        try:
            self._next_id = max(1, int(data.get('next_id', 1)))
        except (TypeError, ValueError):
            self._next_id = 1

        for event in data.get('events') or []:
            if isinstance(event, dict):
                event['replay'] = True
                self.events.append(event)

        for uid, stat in (data.get('stats') or {}).items():
            if isinstance(stat, dict):
                stat['uid'] = str(uid)
                self.stats[str(uid)] = stat

        for uid, stat in (data.get('map_stats') or {}).items():
            if isinstance(stat, dict):
                stat['uid'] = str(uid)
                self.map_stats[str(uid)] = stat

        for uid, team in (data.get('teams') or {}).items():
            if team:
                self.teams[str(uid)] = team

        return True

    def _save_locked(self, force=False):
        if not self.state_path:
            return
        now = time.time()
        if not force and (not self._dirty or now - self._last_save < self.save_interval):
            return
        payload = {
            'next_id': self._next_id,
            'events': list(self.events),
            'stats': self.stats,
            'map_stats': self.map_stats,
            'teams': self.teams,
        }
        try:
            os.makedirs(os.path.dirname(self.state_path), exist_ok=True)
            tmp = self.state_path + '.tmp'
            with open(tmp, 'w', encoding='utf-8') as f:
                json.dump(payload, f, ensure_ascii=False)
            os.replace(tmp, self.state_path)
            self._dirty = False
            self._last_save = now
        except OSError:
            pass

    def save(self):
        with self._lock:
            self._save_locked(force=True)

    # ------------------------------------------------------------------
    # Файлы логов
    # ------------------------------------------------------------------
    def _files(self):
        try:
            names = [
                name for name in os.listdir(self.logs_dir)
                if name.lower().endswith('.log')
            ]
        except OSError:
            return []
        paths = [os.path.join(self.logs_dir, name) for name in names]
        try:
            paths.sort(key=lambda p: (os.path.getmtime(p), p))
        except OSError:
            paths.sort()
        return paths

    @staticmethod
    def _file_id(path):
        st = os.stat(path)
        return [st.st_dev, st.st_ino]

    def _skip(self, path):
        try:
            st = os.stat(path)
        except OSError:
            return
        self._offsets[path] = {'ino': [st.st_dev, st.st_ino], 'offset': st.st_size}
        self._partial.pop(path, None)

    def _seed_file(self, path):
        """Прочитать хвост самого свежего лога, чтобы панель открылась не пустой."""
        try:
            with open(path, 'rb') as f:
                f.seek(0, os.SEEK_END)
                size = f.tell()
                start = max(0, size - 256 * 1024)
                f.seek(start)
                chunk = f.read()
        except OSError:
            return
        if start > 0:
            chunk = chunk.split(b'\n', 1)[-1]
        lines = chunk.decode('utf-8', 'ignore').splitlines()[-EVENT_SEED_LINES:]
        for line in lines:
            try:
                self.parse_line(line, replay=True)
            except Exception:
                continue

    def _read_new(self, path):
        try:
            st = os.stat(path)
        except OSError:
            return []
        ino = [st.st_dev, st.st_ino]
        state = self._offsets.get(path)

        if state is None:
            start = 0
        elif state.get('ino') != ino or st.st_size < state.get('offset', 0):
            # Файл пересоздан / обрезан — читаем с начала.
            start = 0
            self._partial.pop(path, None)
        else:
            start = state.get('offset', 0)

        try:
            with open(path, 'rb') as f:
                f.seek(start)
                chunk = f.read()
                end = f.tell()
        except OSError:
            return []

        self._offsets[path] = {'ino': ino, 'offset': end}
        if not chunk:
            return []

        data = self._partial.pop(path, b'') + chunk
        parts = data.split(b'\n')
        self._partial[path] = parts.pop() if parts else b''
        text = b'\n'.join(parts).decode('utf-8', 'ignore')

        lines = []
        for line in text.splitlines():
            try:
                event = self.parse_line(line)
            except Exception:
                event = None
            if event:
                lines.append(event)
        return lines

    # ------------------------------------------------------------------
    # Публичное API
    # ------------------------------------------------------------------
    def scan(self):
        """Прочитать новые строки логов. Возвращает список новых событий."""
        with self._lock:
            files = self._files()
            if not files:
                self._save_locked()
                return []

            if not self._initialized:
                if self._has_state:
                    # История уже в state-файле, старые логи не перечитываем.
                    for path in files:
                        self._skip(path)
                else:
                    self._seed_file(files[-1])
                    for path in files:
                        self._skip(path)
                self._initialized = True

            new_events = []
            for path in files:
                new_events.extend(self._read_new(path))
            if new_events:
                self._dirty = True
            self._save_locked()
            return new_events

    def reset(self):
        """Сбросить killfeed и статистику (команды игроков оставить)."""
        with self._lock:
            self.events.clear()
            self.stats.clear()
            self.map_stats.clear()
            self._next_id = 1
            self._dirty = True
            self._save_locked(force=True)

    def recent(self, limit=100):
        with self._lock:
            events = list(self.events)[-limit:]
        events.reverse()
        return events

    def leaderboard(self, limit=30):
        with self._lock:
            rows = [dict(stat) for stat in self.stats.values()]
        for row in rows:
            row['team_label'] = team_label(row.get('team'))
            row['team_class'] = team_class(row.get('team'))
            kills = int(row.get('kills') or 0)
            deaths = int(row.get('deaths') or 0)
            row['kills'] = kills
            row['deaths'] = deaths
            row['kd'] = round(kills / deaths, 2) if deaths else float(kills)
        rows.sort(key=lambda r: (-r['kills'], r['deaths'], str(r.get('name', '')).lower()))
        return rows[:limit]

    def map_leaderboard(self):
        """Статистика игроков только текущей карты."""
        with self._lock:
            rows = [dict(stat) for stat in self.map_stats.values()]
        return rows

    def decorate_players(self, players):
        """Добавить к игрокам из `status` команду и K/D из killfeed."""
        with self._lock:
            for player in players:
                uid = str(player.get('userid', ''))
                stat = self.stats.get(uid)
                if stat is None:
                    # Fallback для переподключений с тем же именем (LAN).
                    for candidate in self.stats.values():
                        if candidate.get('name') == player.get('name'):
                            stat = candidate
                            break

                team = self.teams.get(uid) or (stat or {}).get('team') or ''
                player['team'] = team
                player['team_class'] = team_class(team)
                player['team_label'] = team_label(team)

                kills = int((stat or {}).get('kills') or 0)
                deaths = int((stat or {}).get('deaths') or 0)
                player['kills'] = kills
                player['deaths'] = deaths
                player['kd'] = round(kills / deaths, 2) if deaths else float(kills)

    # ------------------------------------------------------------------
    # Парсинг строки лога
    # ------------------------------------------------------------------
    def parse_line(self, line, replay=False):
        match = _LINE_RE.match(line.strip())
        if not match:
            return None
        date, clock, body = match.groups()
        return self._parse_body(date, clock, body, replay=replay)

    def _parse_body(self, date, clock, body, replay=False):
        base = {'date': date, 'time': clock, 'replay': replay}

        match = _LOAD_MAP_RE.match(body)
        if match:
            self.map_stats = {}
            return self._add_event(base, {
                'type': 'map_load',
                'map': match.group(1),
            })

        match = _TEAM_TRIGGER_RE.match(body)
        if match:
            team, reason, score_ct, score_t = match.groups()
            # Intermission_* — это уже завершение карты по лимиту, а не победа
            # в отдельном раунде; иначе можно посчитать один раунд дважды.
            if reason.startswith('Intermission_'):
                return None
            side = 'ct' if team == 'CT' else 't'
            return self._add_event(base, {
                'type': 'round_win',
                'team': team,
                'side': side,
                'reason': reason,
                'score_ct': int(score_ct),
                'score_t': int(score_t),
            })

        match = _KILL_RE.match(body)
        if match:
            (kname, kuid, ksteam, kteam,
             vname, vuid, vsteam, vteam, weapon) = match.groups()
            teamkill = bool(kteam and vteam and kteam == vteam
                            and kteam not in ('Unassigned', 'SPECTATOR'))
            killer = self._stat(kuid, kname, ksteam)
            killer['kills'] = int(killer.get('kills') or 0) + 1
            killer['team'] = kteam
            if teamkill:
                killer['teamkills'] = int(killer.get('teamkills') or 0) + 1
            victim = self._stat(vuid, vname, vsteam)
            victim['deaths'] = int(victim.get('deaths') or 0) + 1
            victim['team'] = vteam
            mkiller = self._map_stat(kuid, kname, ksteam, kteam)
            mkiller['kills'] = int(mkiller.get('kills') or 0) + 1
            mvictim = self._map_stat(vuid, vname, vsteam, vteam)
            mvictim['deaths'] = int(mvictim.get('deaths') or 0) + 1
            self._set_team(kuid, kteam)
            self._set_team(vuid, vteam)
            return self._add_event(base, {
                'type': 'kill',
                'killer': kname, 'killer_uid': kuid,
                'killer_steam': ksteam, 'killer_team': kteam,
                'victim': vname, 'victim_uid': vuid,
                'victim_steam': vsteam, 'victim_team': vteam,
                'weapon': weapon, 'teamkill': teamkill,
            })

        match = _SUICIDE_RE.match(body)
        if match:
            name, uid, steam, team, weapon = match.groups()
            stat = self._stat(uid, name, steam)
            stat['deaths'] = int(stat.get('deaths') or 0) + 1
            stat['suicides'] = int(stat.get('suicides') or 0) + 1
            stat['team'] = team
            mstat = self._map_stat(uid, name, steam, team)
            mstat['deaths'] = int(mstat.get('deaths') or 0) + 1
            self._set_team(uid, team)
            return self._add_event(base, {
                'type': 'suicide',
                'victim': name, 'victim_uid': uid,
                'victim_steam': steam, 'victim_team': team,
                'weapon': weapon,
            })

        match = _CONNECT_RE.match(body)
        if match:
            name, uid, steam, team, address = match.groups()
            self._stat(uid, name, steam)['team'] = team
            self._set_team(uid, team)
            return self._add_event(base, {
                'type': 'connect',
                'name': name, 'uid': uid, 'steam': steam,
                'team': team, 'address': address,
                'is_bot': steam.upper() == 'BOT' or address == 'none',
            })

        match = _ENTER_RE.match(body)
        if match:
            name, uid, steam, team = match.groups()
            self._set_team(uid, team)
            return self._add_event(base, {
                'type': 'enter',
                'name': name, 'uid': uid, 'steam': steam,
                'team': team,
                'is_bot': steam.upper() == 'BOT',
            })

        match = _DISCONNECT_RE.match(body)
        if match:
            name, uid, steam, team, reason = match.groups()
            self._set_team(uid, '')
            self.teams.pop(str(uid), None)
            return self._add_event(base, {
                'type': 'disconnect',
                'name': name, 'uid': uid, 'steam': steam,
                'team': team, 'reason': reason,
                'is_bot': steam.upper() == 'BOT',
            })

        match = _JOIN_RE.match(body)
        if match:
            name, uid, steam, team, newteam = match.groups()
            self._stat(uid, name, steam)['team'] = newteam
            self._set_team(uid, newteam)
            return self._add_event(base, {
                'type': 'join',
                'name': name, 'uid': uid, 'steam': steam,
                'team': newteam, 'old_team': team,
                'is_bot': steam.upper() == 'BOT',
            })

        match = _NAME_RE.match(body)
        if match:
            name, uid, steam, team, newname = match.groups()
            stat = self._stat(uid, name, steam)
            stat['name'] = newname
            return self._add_event(base, {
                'type': 'name',
                'name': name, 'new_name': newname,
                'uid': uid, 'steam': steam, 'team': team,
                'is_bot': steam.upper() == 'BOT',
            })

        match = _SAY_RE.match(body)
        if match:
            name, uid, steam, team, text = match.groups()
            return self._add_event(base, {
                'type': 'say',
                'name': name, 'uid': uid, 'steam': steam,
                'team': team, 'text': text,
                'is_bot': steam.upper() == 'BOT',
            })

        return None

    # ------------------------------------------------------------------
    # Внутренние помощники
    # ------------------------------------------------------------------
    def _stat(self, uid, name, steam):
        key = str(uid)
        stat = self.stats.get(key)
        if stat is None:
            stat = {
                'uid': key,
                'name': name or '',
                'steam': steam or '',
                'team': '',
                'kills': 0,
                'deaths': 0,
                'teamkills': 0,
                'suicides': 0,
            }
            self.stats[key] = stat
        else:
            if name:
                stat['name'] = name
            if steam:
                stat['steam'] = steam
        return stat

    def _map_stat(self, uid, name, steam, team=''):
        key = str(uid)
        stat = self.map_stats.get(key)
        if stat is None:
            stat = {
                'uid': key,
                'name': name or '',
                'steam': steam or '',
                'team': team or '',
                'kills': 0,
                'deaths': 0,
            }
            self.map_stats[key] = stat
        else:
            if name:
                stat['name'] = name
            if steam:
                stat['steam'] = steam
            if team:
                stat['team'] = team
        return stat

    def _set_team(self, uid, team):
        key = str(uid)
        if team:
            self.teams[key] = team
            stat = self.stats.get(key)
            if stat is not None:
                stat['team'] = team
        else:
            self.teams.pop(key, None)

    def _add_event(self, base, fields):
        event = dict(base)
        event.update(fields)
        event['id'] = self._next_id
        self._next_id += 1
        self.events.append(event)
        self._dirty = True
        return event
