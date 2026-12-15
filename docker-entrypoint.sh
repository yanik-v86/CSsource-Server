#!/bin/bash
set -e

CSS_DIR=/home/csserver/css-server
CFG_DIR="$CSS_DIR/cstrike/cfg"

# Готовим каталоги
mkdir -p "$CFG_DIR" "$CSS_DIR/cstrike/logs" /home/csserver/web/state

# Steam SDK для Source dedicated server
mkdir -p /home/csserver/.steam/sdk32
if [ -f /home/csserver/steamcmd/linux32/steamclient.so ]; then
  ln -sf /home/csserver/steamcmd/linux32/steamclient.so /home/csserver/.steam/sdk32/steamclient.so
fi

# Гарантируем наличие базового server.cfg
if [ ! -f "$CFG_DIR/server.cfg" ]; then
  cat > "$CFG_DIR/server.cfg" <<'EOF'
// Counter-Strike: Source — базовый конфиг сервера
hostname "KIBERONE · CS:S LAN"
rcon_password "kiberone_css_rcon_2026"
sv_lan 1
sv_password ""
sv_region 255
sv_voiceenable 1
sv_alltalk 0
mp_autoteambalance 1
mp_limitteams 2
mp_autokick 1
mp_tournament 0
mp_friendlyfire 0
mp_roundtime 5
mp_freezetime 6
mp_buytime 0.5
mp_c4timer 30
mp_startmoney 5000
mp_timelimit 30
mp_maxrounds 0
mp_winlimit 0
mp_forcecamera 1
mp_forcechasecam 0
mp_hostagepenalty 0
mp_consistency 1
motdfile "motd.txt"
motdfile_text "motd_text.txt"
log on
sv_logfile 1
sv_logflush 1
sv_log_onefile 0
sv_logbans 1
sv_logecho 1
exec banned_user.cfg
exec banned_ip.cfg
EOF
fi

# Синхронизируем RCON-пароль с переменной окружения
python3 - "$CFG_DIR/server.cfg" "${RCON_PASSWORD:-}" <<'PY'
import re
import sys

path, password = sys.argv[1], sys.argv[2]
try:
    with open(path, encoding='utf-8', errors='ignore') as f:
        text = f.read()
except OSError:
    text = ''
line = f'rcon_password "{password}"'
if re.search(r'(?im)^\s*rcon_password\b', text):
    text = re.sub(r'(?im)^\s*rcon_password\b.*$', line, text, count=1)
else:
    text = text.rstrip() + '\n' + line + '\n'
with open(path, 'w', encoding='utf-8') as f:
    f.write(text)
PY

# Пустые ban-файлы, чтобы exec не ругался
touch "$CFG_DIR/banned_user.cfg" "$CFG_DIR/banned_ip.cfg"

# MOTD-экран приветствия (создаётся панелью/примонтирован из репозитория)
if [ ! -f "$CSS_DIR/cstrike/motd.txt" ]; then
  printf '%s\n' \
    'Добро пожаловать на турнирный сервер KIBERONE.' \
    'Выберите команду и дождитесь начала раунда.' \
    > "$CSS_DIR/cstrike/motd.txt"
fi
if [ ! -f "$CSS_DIR/cstrike/motd_text.txt" ]; then
  printf '%s\n' \
    'Добро пожаловать на турнирный сервер KIBERONE.' \
    'Выберите команду и дождитесь начала раунда.' \
    > "$CSS_DIR/cstrike/motd_text.txt"
fi

# 1) Веб-панель в фоне
cd /home/csserver/web
export STATE_DIR=/home/csserver/web/state
python3 app.py &
WEB_PID=$!

# 2) Игровой сервер в foreground (PID 1 => контейнер живёт пока жив сервер)
cd "$CSS_DIR"
export LD_LIBRARY_PATH=".:bin:${LD_LIBRARY_PATH}"

EXTRA=()
if [ -n "${GSLT:-}" ]; then
  EXTRA+=(+sv_setsteamaccount "$GSLT")
fi

trap 'kill "$WEB_PID" 2>/dev/null || true' SIGTERM SIGINT

exec ./srcds_run -game cstrike -console -condebug -strictportbind \
  -ip "${IP:-0.0.0.0}" -port "${PORT:-27015}" \
  +maxplayers "${MAXPLAYERS:-20}" +map "${MAP:-de_dust2}" \
  +exec server.cfg +rcon_password "${RCON_PASSWORD}" \
  +sv_lan "${SV_LAN:-1}" +log on "${EXTRA[@]}"
