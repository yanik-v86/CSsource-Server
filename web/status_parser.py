import re


# CS:S `status`:
#   #      3 "player" STEAM_ID_LAN  10:15  43  0 active 192.168.88.100:27005
#   #      4 "Bot"    BOT                              active
# Некоторые сборки Source добавляют слот вторым числом.
_PLAYER_RE = re.compile(r'^#\s*(\d+)(?:\s+(\d+))?\s+"(.*)"\s*(.*)$')
_USERS_RE = re.compile(r'^(\d+):(\d+):"(.*)"\s*$')

_PLAYERS_RE = re.compile(
    r'players\s*:\s*(\d+)(?:\s+humans?,\s*(\d+)\s+bots?)?\s*\((\d+)\s*max\)',
    re.I,
)


def _parse_player(line: str):
    m = _PLAYER_RE.match(line)
    if not m:
        return None

    first, second, name, rest = m.groups()
    if second is not None:
        slot, userid = int(first), second
    else:
        slot, userid = None, first

    tokens = rest.split()
    if not tokens:
        return None

    uniqueid = tokens[0]
    is_bot = uniqueid.upper() == 'BOT'

    if is_bot or len(tokens) < 5:
        return {
            'slot': slot,
            'userid': userid,
            'name': name,
            'uniqueid': uniqueid,
            'connected': '',
            'ping': 0,
            'loss': 0,
            'state': tokens[1] if len(tokens) > 1 else '',
            'rate': '',
            'address': '',
            'is_bot': is_bot,
        }

    connected = tokens[1]
    try:
        ping = int(tokens[2])
    except ValueError:
        ping = 0
    try:
        loss = int(tokens[3])
    except ValueError:
        loss = 0
    state = tokens[4]

    rate = ''
    address = ''
    tail = tokens[5:]
    if len(tail) >= 2:
        rate = tail[0]
        address = tail[-1]
    elif len(tail) == 1:
        if ':' in tail[0] and not tail[0].isdigit():
            address = tail[0]
        else:
            rate = tail[0]

    return {
        'slot': slot,
        'userid': userid,
        'name': name,
        'uniqueid': uniqueid,
        'connected': connected,
        'ping': ping,
        'loss': loss,
        'state': state,
        'rate': rate,
        'address': address,
        'is_bot': is_bot,
    }


def parse_users(raw: str) -> dict:
    """Разобрать вывод `users` (<slot:userid:"name">) в map userid -> slot."""
    users = {}
    for line in raw.splitlines():
        m = _USERS_RE.match(line.strip())
        if m:
            slot, userid, name = m.groups()
            users[userid] = {'slot': int(slot), 'name': name}
    return users


def parse_status(raw: str) -> dict:
    """Разобрать вывод RCON-команды `status` сервера Source."""
    data = {
        'hostname': '',
        'version': '',
        'address': '',
        'map': '',
        'os': '',
        'server_type': '',
        'players_count': 0,
        'bots': 0,
        'max_players': 0,
        'players': [],
    }
    if not raw or raw.startswith('Ошибка'):
        return data

    for line in raw.splitlines():
        line = line.strip()
        low = line.lower()
        if low.startswith('hostname:'):
            data['hostname'] = line.split(':', 1)[1].strip()
        elif low.startswith('version'):
            data['version'] = line.split(':', 1)[1].strip() if ':' in line else line
        elif low.startswith(('udp/ip', 'tcp/ip', 'ip ')):
            data['address'] = line.split(':', 1)[1].strip() if ':' in line else ''
        elif low.startswith('os'):
            data['os'] = line.split(':', 1)[1].strip() if ':' in line else ''
        elif low.startswith('type'):
            data['server_type'] = line.split(':', 1)[1].strip() if ':' in line else ''
        elif low.startswith('map'):
            m = re.search(r'map\s*:\s*(\S+)', line, re.I)
            if m:
                data['map'] = m.group(1)
        elif low.startswith('players'):
            m = _PLAYERS_RE.search(line)
            if m:
                data['players_count'] = int(m.group(1))
                data['bots'] = int(m.group(2) or 0)
                data['max_players'] = int(m.group(3))

    for line in raw.splitlines():
        player = _parse_player(line.strip())
        if player:
            data['players'].append(player)

    if not data['players_count']:
        data['players_count'] = sum(1 for p in data['players'] if not p['is_bot'])

    return data
