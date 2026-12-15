/* ============================================================
   LETSPLAY CS:S — Admin Panel client
   ============================================================ */
(function () {
  'use strict';

  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

  // ---------- helpers ----------
  function toast(message, kind = 'info', ttl = 3800) {
    const box = $('#toasts');
    if (!box) return;
    const el = document.createElement('div');
    el.className = 'toast ' + kind;
    el.textContent = message;
    box.appendChild(el);
    setTimeout(() => {
      el.style.transition = 'opacity .3s, transform .3s';
      el.style.opacity = '0';
      el.style.transform = 'translateX(20px)';
      setTimeout(() => el.remove(), 320);
    }, ttl);
  }

  async function api(url, options = {}) {
    const opts = Object.assign({ headers: { 'Content-Type': 'application/json' } }, options);
    if (opts.body && typeof opts.body !== 'string') opts.body = JSON.stringify(opts.body);
    const res = await fetch(url, opts);
    let data = {};
    try { data = await res.json(); } catch (e) { /* ignore */ }
    if (!res.ok || data.ok === false) {
      throw new Error(data.error || ('HTTP ' + res.status));
    }
    return data;
  }

  function esc(value) {
    return String(value == null ? '' : value)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }

  // ---------- tabs ----------
  function switchTab(name) {
    $$('.tab').forEach(t => t.classList.toggle('active', t.dataset.tab === name));
    $$('.panel').forEach(p => p.classList.toggle('active', p.id === 'panel-' + name));
    try { localStorage.setItem('css_tab', name); } catch (e) {}
    if (name === 'match' || name === 'server') loadSettings();
    if (name === 'league') loadLeague();
  }

  $$('.tab').forEach(tab => tab.addEventListener('click', () => switchTab(tab.dataset.tab)));

  // ---------- live status ----------
  function setText(id, value) {
    const el = document.getElementById(id);
    if (el) el.textContent = value;
  }

  function setConn(online) {
    const dot = $('#conn-dot');
    const label = $('#conn-label');
    if (!dot) return;
    dot.classList.toggle('online', !!online);
    dot.classList.toggle('offline', !online);
    if (label) label.textContent = online ? 'online' : 'offline';
  }

  function pingClass(ping) {
    if (ping <= 40) return 'ping-good';
    if (ping <= 90) return 'ping-mid';
    return 'ping-bad';
  }

  function playerRows(players) {
    const columns = 9;
    if (!players || !players.length) {
      return '<tbody><tr><td colspan="' + columns + '" class="empty">На сервере нет игроков</td></tr></tbody>';
    }
    const head = '<thead><tr>' +
      '<th>#</th><th>Игрок</th><th>Команда</th><th>SteamID</th><th>K/D</th>' +
      '<th>Подключён</th><th>Ping</th><th>Loss</th><th>Действия</th>' +
      '</tr></thead>';
    const body = players.map(p => {
      const name = esc(p.name);
      const uid = esc(p.userid);
      const kills = Number(p.kills || 0);
      const deaths = Number(p.deaths || 0);
      const kd = deaths ? (kills / deaths).toFixed(2) : kills.toFixed(2);
      const teamClass = esc(p.team_class || 'none');
      const teamLabel = esc(p.team_label || '—');
      const actions = '<div class="row-actions">' +
          '<button class="btn small" data-team="ct" data-userid="' + uid + '" title="Перевести в CT">CT</button>' +
          '<button class="btn small" data-team="t" data-userid="' + uid + '" title="Перевести в T">T</button>' +
          '<button class="btn small ghost" data-team="spec" data-userid="' + uid + '" title="В наблюдатели">SPEC</button>' +
          '<button class="btn small ghost" data-rename data-userid="' + uid + '" data-name="' + name + '" title="Переименовать">Имя</button>' +
          (p.is_bot
            ? '<span class="muted">бот</span>'
            : '<button class="btn small" data-kick="' + uid + '">Кик</button>' +
              '<button class="btn small danger" data-ban="' + uid + '">Бан</button>') +
        '</div>';
      return '<tr>' +
        '<td class="mono">' + esc(p.slot) + '</td>' +
        '<td class="pname">' + name + '</td>' +
        '<td><span class="team-pill ' + teamClass + '">' + teamLabel + '</span></td>' +
        '<td class="mono">' + esc(p.uniqueid || '—') + '</td>' +
        '<td class="mono"><span class="frag">' + kills + '</span> / ' + deaths +
          ' <span class="kd">(' + kd + ')</span></td>' +
        '<td class="mono">' + esc(p.connected || '—') + '</td>' +
        '<td class="mono ' + pingClass(p.ping) + '">' + esc(p.ping) + '</td>' +
        '<td class="mono">' + esc(p.loss) + '</td>' +
        '<td>' + actions + '</td>' +
      '</tr>';
    }).join('');
    return head + '<tbody>' + body + '</tbody>';
  }

  function renderStatus(d) {
    const online = !!d.online;
    setConn(online);

    const stateEl = $('#stat-state');
    if (stateEl) {
      stateEl.textContent = online ? 'ONLINE' : 'OFFLINE';
      stateEl.className = 'stat-value ' + (online ? 'online' : 'offline');
    }

    setText('stat-map', d.map || '—');
    setText('stat-hostname', d.hostname || '—');
    const address = d.address || '—';
    setText('stat-address', d.bots ? address + ' · ботов: ' + d.bots : address);
    setText('stat-version', d.version ? d.version.slice(0, 48) : '—');
    setText('stat-players', d.players_count || (d.players ? d.players.length : 0));
    setText('stat-max', d.max_players || 0);

    const players = d.players || [];
    const rows = playerRows(players);
    const ov = $('#ov-players'); if (ov) ov.innerHTML = rows;
    const pl = $('#pl-players'); if (pl) pl.innerHTML = rows;
    setText('ov-count', players.length);
    setText('pl-count', players.length);
  }

  // ---------- killfeed / events ----------
  let latestEvents = [];
  let latestStats = [];
  let latestSeries = null;
  let latestSettings = {};
  let eventFilter = 'all';

  function teamPill(teamClass, teamLabel) {
    if (!teamClass) return '<span class="team-pill none">—</span>';
    return '<span class="team-pill ' + esc(teamClass) + '">' + esc(teamLabel || '—') + '</span>';
  }

  function renderKillfeed(events) {
    const feed = $('#killfeed');
    if (!feed) return;
    const kills = (events || []).filter(e => e.type === 'kill' || e.type === 'suicide').slice(0, 12);
    setText('kf-count', kills.length);
    if (!kills.length) {
      feed.innerHTML = '<p class="muted">Пока нет убийств. События появятся из логов сервера.</p>';
      return;
    }
    feed.innerHTML = kills.map(e => {
      if (e.type === 'suicide') {
        return '<div class="kill-row">' +
          '<span class="kill-time mono">' + esc(e.time) + '</span>' +
          teamPill('', '—') +
          '<span class="kill-name">' + esc(e.victim) + '</span>' +
          '<span class="kill-verb">покончил с собой</span>' +
          '<span class="kill-weapon mono">' + esc(e.weapon || 'world') + '</span>' +
        '</div>';
      }
      return '<div class="kill-row' + (e.teamkill ? ' teamkill' : '') + '">' +
        '<span class="kill-time mono">' + esc(e.time) + '</span>' +
        teamPill(e.killer_team && e.killer_team !== 'Unassigned' ? (e.killer_team === 'CT' ? 'ct' : 't') : '',
                 e.killer_team === 'CT' ? 'CT' : (e.killer_team ? 'T' : '—')) +
        '<span class="kill-name">' + esc(e.killer) + '</span>' +
        '<span class="kill-weapon mono">' + esc(e.weapon) + '</span>' +
        '<span class="kill-arrow">→</span>' +
        teamPill(e.victim_team && e.victim_team !== 'Unassigned' ? (e.victim_team === 'CT' ? 'ct' : 't') : '',
                 e.victim_team === 'CT' ? 'CT' : (e.victim_team ? 'T' : '—')) +
        '<span class="kill-name">' + esc(e.victim) + '</span>' +
        (e.teamkill ? '<span class="kill-tk">TK</span>' : '') +
      '</div>';
    }).join('');
  }

  function eventMatches(e) {
    if (e.type === 'enter' || e.type === 'map_load') return false;
    if (eventFilter === 'all') return true;
    if (eventFilter === 'kill') return e.type === 'kill' || e.type === 'suicide';
    if (eventFilter === 'connect') return ['connect', 'disconnect', 'join', 'name'].includes(e.type);
    if (eventFilter === 'say') return e.type === 'say';
    return false;
  }

  function eventLine(e) {
    const time = '<span class="event-time mono">' + esc(e.time) + '</span>';
    if (e.type === 'round_win') {
      const side = e.side === 'ct' ? 'ct' : 't';
      const label = side === 'ct' ? 'CT' : 'T';
      const reasons = {
        Target_Bombed: 'бомба взорвана',
        Target_Saved: 'время вышло',
        Bomb_Defused: 'бомба обезврежена',
        All_Hostages_Rescued: 'заложники спасены',
        Hostages_Not_Rescued: 'заложники не спасены',
        Terrorists_Eliminated: 'террористы уничтожены',
        CTs_Eliminated: 'спецназ уничтожен',
      };
      const reason = reasons[e.reason] || e.reason || '';
      return '<div class="event-item round-win">' + time +
        '<span class="event-icon">🏆</span><span class="event-text">Победа ' +
        teamPill(side, label) + ' <span class="event-verb">— ' + esc(reason) + '</span></span></div>';
    }
    if (e.type === 'kill') {
      return '<div class="event-item kill' + (e.teamkill ? ' teamkill' : '') + '">' + time +
        '<span class="event-icon">☠</span>' +
        '<span class="event-text"><b>' + esc(e.killer) + '</b> ' +
        teamPill(e.killer_team === 'CT' ? 'ct' : (e.killer_team ? 't' : ''), e.killer_team === 'CT' ? 'CT' : 'T') +
        ' <span class="event-verb">убил</span> ' +
        '<b>' + esc(e.victim) + '</b> ' +
        teamPill(e.victim_team === 'CT' ? 'ct' : (e.victim_team ? 't' : ''), e.victim_team === 'CT' ? 'CT' : 'T') +
        ' <span class="event-verb">из</span> <code>' + esc(e.weapon) + '</code></span></div>';
    }
    if (e.type === 'suicide') {
      return '<div class="event-item">' + time +
        '<span class="event-icon">☠</span><span class="event-text"><b>' + esc(e.victim) +
        '</b> покончил с собой <code>' + esc(e.weapon || 'world') + '</code></span></div>';
    }
    if (e.type === 'connect') {
      return '<div class="event-item">' + time +
        '<span class="event-icon">→</span><span class="event-text"><b>' + esc(e.name) +
        '</b> подключился <span class="dim mono">' + esc(e.address || '') + '</span></span></div>';
    }
    if (e.type === 'disconnect') {
      return '<div class="event-item">' + time +
        '<span class="event-icon">←</span><span class="event-text"><b>' + esc(e.name) +
        '</b> вышел <span class="dim">(' + esc(e.reason || '') + ')</span></span></div>';
    }
    if (e.type === 'join') {
      return '<div class="event-item">' + time +
        '<span class="event-icon">⇄</span><span class="event-text"><b>' + esc(e.name) +
        '</b> выбрал команду ' + teamPill(e.team === 'CT' ? 'ct' : 't', e.team === 'CT' ? 'CT' : 'T') + '</span></div>';
    }
    if (e.type === 'name') {
      return '<div class="event-item">' + time +
        '<span class="event-icon">✎</span><span class="event-text"><b>' + esc(e.name) +
        '</b> сменил имя на <b>' + esc(e.new_name) + '</b></span></div>';
    }
    if (e.type === 'say') {
      return '<div class="event-item say">' + time +
        '<span class="event-icon">💬</span><span class="event-text"><b>' + esc(e.name) +
        ':</b> ' + esc(e.text) + '</span></div>';
    }
    return '';
  }

  function renderEventFeed(events) {
    const feed = $('#event-feed');
    if (!feed) return;
    const rows = (events || []).filter(eventMatches).slice(0, 120);
    setText('ev-count', rows.length);
    if (!rows.length) {
      feed.innerHTML = '<p class="muted">Событий нет.</p>';
      return;
    }
    feed.innerHTML = rows.map(eventLine).join('');
  }

  function renderStats(rows) {
    const table = $('#stats-table');
    if (!table) return;
    if (!rows || !rows.length) {
      table.innerHTML = '<tbody><tr><td colspan="7" class="empty">Статистика пуста</td></tr></tbody>';
      return;
    }
    const head = '<thead><tr><th>#</th><th>Игрок</th><th>Команда</th>' +
      '<th>K</th><th>D</th><th>K/D</th><th>TK</th></tr></thead>';
    const body = rows.map((r, i) => {
      const kills = Number(r.kills || 0);
      const deaths = Number(r.deaths || 0);
      const kd = deaths ? (kills / deaths).toFixed(2) : kills.toFixed(2);
      return '<tr>' +
        '<td class="mono">' + (i + 1) + '</td>' +
        '<td class="pname">' + esc(r.name || '—') + '</td>' +
        '<td><span class="team-pill ' + esc(r.team_class || 'none') + '">' + esc(r.team_label || '—') + '</span></td>' +
        '<td class="mono frag">' + kills + '</td>' +
        '<td class="mono">' + deaths + '</td>' +
        '<td class="mono">' + kd + '</td>' +
        '<td class="mono">' + Number(r.teamkills || 0) + '</td>' +
      '</tr>';
    }).join('');
    table.innerHTML = head + '<tbody>' + body + '</tbody>';
  }

  function renderEvents(data) {
    if (!data) return;
    latestEvents = data.events || [];
    latestStats = data.stats || [];
    renderKillfeed(latestEvents);
    renderEventFeed(latestEvents);
    renderStats(latestStats);
  }

  async function loadEvents() {
    try {
      renderEvents(await api('/api/events'));
    } catch (e) { /* тихо: статус и так обновляется */ }
  }

  // ---------- player registry ----------
  let registryPlayers = [];
  let registryPasswordLength = 4;

  function applyPasswordLength(length) {
    const value = Number(length) || 4;
    registryPasswordLength = value;
    const input = $('#reg-password-length');
    if (input) input.value = value;
    const regPassword = $('#reg-password');
    if (regPassword) regPassword.placeholder = 'Пусто — сгенерировать (' + value + ' симв.)';
    const help = $('#reg-edit-password-help');
    if (help) {
      help.textContent = '3–64 символа без пробелов. Оставьте пустым — сгенерируем автоматически (' +
        value + ' симв.).';
    }
  }

  function renderRegistry(players, authPlugin, requireAuth, passwordLength) {
    const table = $('#registry-table');
    if (!table) return;
    registryPlayers = players || [];
    setText('reg-count', registryPlayers.length);
    const hint = $('#reg-hint');
    if (hint && typeof authPlugin === 'boolean') {
      hint.textContent = authPlugin
        ? 'Плагин входа активен'
        : 'Плагин входа не установлен в образе — пересоберите образ';
    }
    if (typeof requireAuth === 'boolean') {
      const req = $('#reg-require');
      if (req) req.checked = requireAuth;
    }
    if (passwordLength != null) applyPasswordLength(passwordLength);
    if (!registryPlayers.length) {
      table.innerHTML = '<tbody><tr><td colspan="6" class="empty">Пока нет зарегистрированных игроков</td></tr></tbody>';
      return;
    }
    const head = '<thead><tr><th>Имя</th><th>Пароль</th><th>Команда</th><th>SteamID</th><th>Статус</th><th>Действия</th></tr></thead>';
    const body = registryPlayers.map(p => {
      const team = p.team || 'spec';
      const teamClass = team === 'ct' ? 'ct' : (team === 't' ? 't' : 'none');
      const teamLabel = team === 'ct' ? 'CT' : (team === 't' ? 'T' : 'SPEC');
      const enabled = p.enabled !== false;
      return '<tr data-reg-id="' + esc(p.id) + '"' + (enabled ? '' : ' class="disabled"') + '>' +
        '<td class="pname">' + esc(p.name) + '</td>' +
        '<td class="mono">' + esc(p.password) + '</td>' +
        '<td><span class="team-pill ' + teamClass + '">' + teamLabel + '</span></td>' +
        '<td class="mono">' + esc(p.steamid || '* — любой') + '</td>' +
        '<td>' + (enabled ? '<span class="badge ok">Активен</span>' : '<span class="badge warn">Отключён</span>') + '</td>' +
        '<td><div class="row-actions">' +
          '<button class="btn small ghost" data-reg-copy="' + esc(p.password) + '">Копировать</button>' +
          '<button class="btn small" data-reg-password="' + esc(p.id) + '">Сменить пароль</button>' +
          '<button class="btn small' + (enabled ? ' ghost' : ' primary') + '" data-reg-toggle="' + esc(p.id) +
            '" data-reg-enabled="' + (enabled ? '1' : '0') + '">' + (enabled ? 'Отключить' : 'Включить') + '</button>' +
          '<button class="btn small danger" data-reg-delete="' + esc(p.id) + '">Удалить</button>' +
        '</div></td>' +
      '</tr>';
    }).join('');
    table.innerHTML = head + '<tbody>' + body + '</tbody>';
  }

  async function loadRegistry() {
    if (!$('#registry-table')) return;
    try {
      const data = await api('/api/registry');
      renderRegistry(data.players, data.auth_plugin, data.require_auth, data.password_length);
    } catch (e) { /* тихо */ }
  }

  const regPasswordLength = $('#reg-password-length');
  if (regPasswordLength) regPasswordLength.addEventListener('change', async () => {
    const value = parseInt(regPasswordLength.value, 10);
    if (!Number.isInteger(value) || value < 3 || value > 64) {
      toast('Длина пароля: от 3 до 64 символов', 'err');
      regPasswordLength.value = registryPasswordLength;
      return;
    }
    try {
      const data = await api('/api/registry/password-length', {
        method: 'POST',
        body: { password_length: value },
      });
      applyPasswordLength(data.password_length);
      toast('Длина генерируемых паролей: ' + data.password_length + ' симв.', 'ok');
    } catch (e) {
      regPasswordLength.value = registryPasswordLength;
      toast('Ошибка: ' + e.message, 'err');
    }
  });

  const regRequire = $('#reg-require');
  if (regRequire) regRequire.addEventListener('change', async () => {
    const value = regRequire.checked ? '1' : '0';
    try {
      const data = await api('/api/registry/require', {
        method: 'POST',
        body: { require: value },
      });
      regRequire.checked = !!data.require_auth;
      toast(data.require_auth
        ? 'Вход обязателен: без пароля игроки сидят в наблюдателях'
        : 'Вход по паролю не обязателен: можно играть без логина', 'ok');
    } catch (e) {
      regRequire.checked = !regRequire.checked;
      toast('Ошибка: ' + e.message, 'err');
    }
  });

  const registryForm = $('#registry-form');
  if (registryForm) registryForm.addEventListener('submit', async (ev) => {
    ev.preventDefault();
    const name = $('#reg-name').value.trim();
    const password = $('#reg-password').value.trim();
    const team = $('#reg-team').value;
    const steamid = $('#reg-steamid').value.trim();
    if (!name) { toast('Укажите имя игрока', 'err'); return; }
    try {
      const data = await api('/api/registry/add', {
        method: 'POST',
        body: { name, password, team, steamid },
      });
      renderRegistry(data.players, data.auth_plugin);
      registryForm.reset();
      toast('Игрок зарегистрирован: ' + data.player.name + ' · пароль ' + data.player.password, 'ok', 6000);
    } catch (e) {
      toast('Ошибка: ' + e.message, 'err');
    }
  });

  // ---------- registry edit modal ----------
  let regEditId = null;
  const regEditModal = $('#reg-edit-modal');
  const regEditForm = $('#reg-edit-form');
  const regEditPassword = $('#reg-edit-password');

  function closeRegEdit() {
    if (regEditModal) regEditModal.hidden = true;
    regEditId = null;
  }

  function openRegEdit(id) {
    const player = registryPlayers.find(x => x.id === id);
    if (!player || !regEditModal) return;
    regEditId = id;
    setText('reg-edit-title', 'Игрок: ' + player.name);
    if (regEditPassword) regEditPassword.value = '';
    regEditModal.hidden = false;
    if (regEditPassword) regEditPassword.focus();
  }

  const registryTable = $('#registry-table');
  if (registryTable) registryTable.addEventListener('dblclick', (ev) => {
    if (ev.target.closest('button, input, select, a')) return;
    const row = ev.target.closest('tr[data-reg-id]');
    if (row) openRegEdit(row.dataset.regId);
  });

  const regEditCancel = $('#reg-edit-cancel');
  if (regEditCancel) regEditCancel.addEventListener('click', closeRegEdit);
  if (regEditModal) regEditModal.addEventListener('mousedown', (ev) => {
    if (ev.target === regEditModal) closeRegEdit();
  });
  document.addEventListener('keydown', (ev) => {
    if (ev.key === 'Escape' && regEditModal && !regEditModal.hidden) closeRegEdit();
  });

  if (regEditForm) regEditForm.addEventListener('submit', async (ev) => {
    ev.preventDefault();
    if (!regEditId) return;
    const player = registryPlayers.find(x => x.id === regEditId);
    const password = regEditPassword ? regEditPassword.value.trim() : '';
    try {
      const data = await api('/api/registry/password', {
        method: 'POST',
        body: { id: regEditId, password },
      });
      closeRegEdit();
      renderRegistry(data.players, data.auth_plugin);
      toast('Пароль игрока ' + (player ? player.name : '') + ' изменён: ' + data.player.password, 'ok', 6000);
    } catch (e) {
      toast('Ошибка: ' + e.message, 'err');
    }
  });

  // ---------- live connection ----------
  let socket = null;
  let fallbackTimer = null;

  function startFallback() {
    if (fallbackTimer) return;
    fallbackTimer = setInterval(async () => {
      try {
        const d = await api('/api/status');
        d.online = d.online !== false;
        renderStatus(d);
      } catch (e) { setConn(false); }
    }, 6000);
  }

  function stopFallback() {
    if (fallbackTimer) { clearInterval(fallbackTimer); fallbackTimer = null; }
  }

  if (window.io) {
    socket = io({ transports: ['websocket', 'polling'] });

    socket.on('connect', () => {
      stopFallback();
      setConn(true);
      socket.emit('request_status');
      socket.emit('request_settings');
      socket.emit('request_events');
      loadWelcome();
    });
    socket.on('disconnect', () => {
      setConn(false);
      startFallback();
    });
    socket.on('status_update', renderStatus);
    socket.on('settings_update', fillSettings);
    socket.on('series_update', renderSeries);
    socket.on('series_notification', renderTournamentWinNotification);
    socket.on('events_update', renderEvents);
    socket.on('league_update', renderLeague);
  } else {
    startFallback();
  }

  // ---------- settings ----------
  function fillSettings(data) {
    if (!data) return;
    latestSettings = Object.assign({}, latestSettings, data);
    $$('[data-cvar]').forEach(el => {
      const cvar = el.dataset.cvar;
      if (!(cvar in data)) return;
      const v = data[cvar];
      if (el.type === 'checkbox') el.checked = (v === '1' || v === 'true');
      else el.value = v;
    });
    updateWinChips();
    if (latestSeries) renderSeries(latestSeries);
  }

  async function loadSettings(force) {
    try {
      const q = force ? '?force=1' : '';
      const data = await api('/api/settings' + q);
      fillSettings(data);
    } catch (e) {
      toast('Не удалось загрузить настройки: ' + e.message, 'err');
    }
  }

  function collectForm(form) {
    const payload = {};
    $$('[data-cvar]', form).forEach(el => {
      payload[el.dataset.cvar] = el.type === 'checkbox' ? (el.checked ? '1' : '0') : el.value;
    });
    return payload;
  }

  $$('.settings-form').forEach(form => {
    form.addEventListener('submit', async (ev) => {
      ev.preventDefault();
      try {
        const data = await api('/api/settings', { method: 'POST', body: collectForm(form) });
        toast('Настройки применены', 'ok');
        if (data.results) {
          const out = $('#console-out');
          if (out) out.textContent = data.results.join('\n');
        }
        loadSettings(true);
      } catch (e) {
        toast('Ошибка: ' + e.message, 'err');
      }
    });
  });

  $$('[data-reload-settings]').forEach(btn =>
    btn.addEventListener('click', () => loadSettings(true)));

  // ---------- welcome ----------
  function fillWelcome(data) {
    if (!data || !data.config) return;
    const cfg = data.config;
    const enabled = $('#welcome-enabled');
    const motdEnabled = $('#welcome-motd-enabled');
    const message = $('#welcome-message');
    const motd = $('#welcome-motd');
    if (enabled) enabled.checked = !!cfg.enabled;
    if (motdEnabled) motdEnabled.checked = !!cfg.motd_enabled;
    if (message) message.value = cfg.message || '';
    if (motd) motd.value = cfg.motd || '';
    const hint = $('#welcome-hint');
    if (hint) {
      hint.textContent = data.sourcemod
        ? 'Личное сообщение через SourceMod (sm_psay)'
        : 'SourceMod не найден: приветствие уйдёт в общий чат';
    }
  }

  async function loadWelcome() {
    try {
      fillWelcome(await api('/api/welcome'));
    } catch (e) { /* форма уже заполнена сервером */ }
  }

  const welcomeForm = $('#welcome-form');
  if (welcomeForm) welcomeForm.addEventListener('submit', async (ev) => {
    ev.preventDefault();
    const enabled = $('#welcome-enabled');
    const motdEnabled = $('#welcome-motd-enabled');
    const message = $('#welcome-message');
    const motd = $('#welcome-motd');
    try {
      const data = await api('/api/welcome', {
        method: 'POST',
        body: {
          enabled: enabled && enabled.checked ? '1' : '0',
          motd_enabled: motdEnabled && motdEnabled.checked ? '1' : '0',
          message: message ? message.value : '',
          motd: motd ? motd.value : '',
        },
      });
      fillWelcome(data);
      toast('Приветствие сохранено', 'ok');
    } catch (e) {
      toast('Ошибка: ' + e.message, 'err');
    }
  });

  // ---------- events ----------
  $$('#event-filters .chip').forEach(chip => {
    chip.addEventListener('click', () => {
      eventFilter = chip.dataset.filter || 'all';
      $$('#event-filters .chip').forEach(c => c.classList.toggle('active', c === chip));
      renderEventFeed(latestEvents);
    });
  });

  const statsReset = $('#stats-reset');
  if (statsReset) statsReset.addEventListener('click', async () => {
    if (!confirm('Сбросить killfeed и статистику?')) return;
    try {
      renderEvents(await api('/api/events/reset', { method: 'POST', body: {} }));
      toast('Статистика сброшена', 'ok');
    } catch (e) {
      toast('Ошибка: ' + e.message, 'err');
    }
  });

  loadEvents();
  loadWelcome();
  loadRegistry();

  // win limit chips
  const winInput = document.querySelector('[data-cvar="mp_winlimit"]');
  function updateWinChips() {
    if (!winInput) return;
    const val = String(winInput.value);
    $$('#winlimit-chips .chip').forEach(c =>
      c.classList.toggle('active', c.dataset.winlimit === val));
  }
  const maxRoundsInput = document.querySelector('[data-cvar="mp_maxrounds"]');
  $$('#winlimit-chips .chip').forEach(chip => {
    chip.addEventListener('click', async () => {
      if (!winInput) return;
      winInput.value = chip.dataset.winlimit;
      if (maxRoundsInput) maxRoundsInput.value = '0';
      updateWinChips();
      try {
        // До N побед: снимаем лимит общего числа раундов, иначе карта
        // может завершиться раньше по mp_maxrounds.
        await api('/api/settings', {
          method: 'POST',
          body: { mp_winlimit: chip.dataset.winlimit, mp_maxrounds: 0 },
        });
        toast('Условие победы: до ' + chip.dataset.winlimit + ' побед', 'ok');
      } catch (e) {
        toast('Ошибка: ' + e.message, 'err');
      }
    });
  });

  // ---------- quick actions ----------
  $$('[data-action="restart-round"]').forEach(b =>
    b.addEventListener('click', async () => {
      if (!confirm('Перезапустить текущий раунд?')) return;
      try { await api('/api/restart', { method: 'POST', body: { kind: 'round' } }); toast('Раунд перезапущен', 'ok'); }
      catch (e) { toast('Ошибка: ' + e.message, 'err'); }
    }));
  $$('[data-action="restart-match"]').forEach(b =>
    b.addEventListener('click', async () => {
      if (!confirm('Сбросить счёт и перезапустить матч?')) return;
      try { await api('/api/restart', { method: 'POST', body: { kind: 'match' } }); toast('Матч перезапущен', 'ok'); }
      catch (e) { toast('Ошибка: ' + e.message, 'err'); }
    }));

  // say
  const sayForm = $('#say-form');
  if (sayForm) sayForm.addEventListener('submit', async (ev) => {
    ev.preventDefault();
    const msg = sayForm.message.value.trim();
    if (!msg) return;
    try {
      await api('/api/say', { method: 'POST', body: { message: msg } });
      sayForm.reset();
      toast('Сообщение отправлено', 'ok');
    } catch (e) { toast('Ошибка: ' + e.message, 'err'); }
  });

  // console
  const consoleForm = $('#console-form');
  if (consoleForm) consoleForm.addEventListener('submit', async (ev) => {
    ev.preventDefault();
    const cmd = consoleForm.command.value.trim();
    if (!cmd) return;
    const out = $('#console-out');
    if (out) out.textContent = '> ' + cmd + '\n…';
    try {
      const data = await api('/api/command', { method: 'POST', body: { command: cmd } });
      if (out) out.textContent = '> ' + cmd + '\n' + (data.result || '(пусто)');
    } catch (e) {
      if (out) out.textContent = '> ' + cmd + '\nОшибка: ' + e.message;
    }
  });

  // kick / ban / rename / team (delegated)
  document.addEventListener('click', async (ev) => {
    const renameBtn = ev.target.closest('[data-rename]');
    if (renameBtn) {
      const current = renameBtn.dataset.name || '';
      const value = prompt('Новое имя игрока:', current);
      if (value === null) return;
      const name = value.trim();
      if (!name || name === current) return;
      try {
        await api('/api/player/rename', {
          method: 'POST',
          body: { userid: renameBtn.dataset.userid, name },
        });
        toast('Игрок переименован: ' + name, 'ok');
        if (socket) socket.emit('request_status');
      } catch (e) {
        toast('Ошибка: ' + e.message, 'err');
      }
      return;
    }

    const teamBtn = ev.target.closest('[data-team]');
    if (teamBtn) {
      const team = teamBtn.dataset.team;
      const labels = { t: 'T', ct: 'CT', spec: 'наблюдатели' };
      try {
        await api('/api/player/team', {
          method: 'POST',
          body: { userid: teamBtn.dataset.userid, team },
        });
        toast('Игрок переведён: ' + (labels[team] || team), 'ok');
        if (socket) socket.emit('request_status');
      } catch (e) {
        toast('Ошибка: ' + e.message, 'err');
      }
      return;
    }

    const kickBtn = ev.target.closest('[data-kick]');
    if (kickBtn) {
      const uid = kickBtn.dataset.kick;
      if (!confirm('Кикнуть игрока (userid ' + uid + ')?')) return;
      try { await api('/api/player/kick', { method: 'POST', body: { userid: uid } }); toast('Игрок кикнут', 'ok'); }
      catch (e) { toast('Ошибка: ' + e.message, 'err'); }
      return;
    }
    const banBtn = ev.target.closest('[data-ban]');
    if (banBtn) {
      const uid = banBtn.dataset.ban;
      const mins = prompt('Забанить на N минут (0 = навсегда):', '0');
      if (mins === null) return;
      try { await api('/api/player/ban', { method: 'POST', body: { userid: uid, minutes: mins } }); toast('Игрок забанен', 'ok'); }
      catch (e) { toast('Ошибка: ' + e.message, 'err'); }
      return;
    }
    const regCopy = ev.target.closest('[data-reg-copy]');
    if (regCopy) {
      const pw = regCopy.dataset.regCopy || '';
      try {
        if (navigator.clipboard && window.isSecureContext) {
          await navigator.clipboard.writeText(pw);
        } else {
          const ta = document.createElement('textarea');
          ta.value = pw;
          ta.style.position = 'fixed';
          ta.style.opacity = '0';
          document.body.appendChild(ta);
          ta.select();
          document.execCommand('copy');
          ta.remove();
        }
        toast('Пароль скопирован', 'ok');
      } catch (e) {
        prompt('Пароль:', pw);
      }
      return;
    }

    const regPass = ev.target.closest('[data-reg-password]');
    if (regPass) {
      openRegEdit(regPass.dataset.regPassword);
      return;
    }

    const regToggle = ev.target.closest('[data-reg-toggle]');
    if (regToggle) {
      const id = regToggle.dataset.regToggle;
      const enabled = regToggle.dataset.regEnabled !== '1';
      const player = registryPlayers.find(x => x.id === id);
      try {
        const data = await api('/api/registry/enabled', {
          method: 'POST',
          body: { id, enabled },
        });
        renderRegistry(data.players, data.auth_plugin);
        toast('Игрок ' + (player ? player.name : '') + (enabled ? ' включён' : ' отключён'), 'ok');
      } catch (e) {
        toast('Ошибка: ' + e.message, 'err');
      }
      return;
    }

    const regDel = ev.target.closest('[data-reg-delete]');
    if (regDel) {
      const id = regDel.dataset.regDelete;
      const player = registryPlayers.find(x => x.id === id);
      if (!confirm('Удалить игрока ' + (player ? player.name : '') + '?')) return;
      try {
        const data = await api('/api/registry/delete', { method: 'POST', body: { id } });
        renderRegistry(data.players, data.auth_plugin);
        toast('Игрок удалён', 'ok');
      } catch (e) {
        toast('Ошибка: ' + e.message, 'err');
      }
      return;
    }

    const mapBtn = ev.target.closest('[data-map]');
    if (mapBtn) {
      const map = mapBtn.dataset.map;
      if (!confirm('Сменить карту на ' + map + '?')) return;
      try { await api('/api/map', { method: 'POST', body: { map } }); toast('Смена карты: ' + map, 'ok'); }
      catch (e) { toast('Ошибка: ' + e.message, 'err'); }
      return;
    }
    const presetBtn = ev.target.closest('[data-config]');
    if (presetBtn) {
      const cfg = presetBtn.dataset.config;
      if (!confirm('Применить конфиг ' + cfg + '?')) return;
      try { await api('/api/config', { method: 'POST', body: { config: cfg } }); toast('Конфиг применён: ' + cfg, 'ok'); loadSettings(true); }
      catch (e) { toast('Ошибка: ' + e.message, 'err'); }
      return;
    }
  });

  // ---------- tournament series ----------
  function targetFor(format) {
    return { BO1: 1, BO3: 2, BO5: 3, BO7: 4 }[format] || 2;
  }

  function seriesWinner(s) {
    const target = targetFor(s.format || 'BO3');
    let ct = 0, t = 0;
    for (const m of (s.maps || [])) {
      if (m === 'ct') ct++;
      else if (m === 't') t++;
      if (ct >= target) return 'ct';
      if (t >= target) return 't';
    }
    const sc = s.ct || 0, st = s.t || 0;
    if (sc >= target && st >= target) return sc >= st ? 'ct' : 't';
    if (sc >= target) return 'ct';
    if (st >= target) return 't';
    return '';
  }

  function renderSeries(s) {
    if (!s) return;
    latestSeries = s;
    const nameEl = $('#series-name');
    const fmtEl = $('#series-format');
    if (nameEl) nameEl.value = s.name || '';
    if (fmtEl && s.format) fmtEl.value = s.format;
    setText('series-name-ct', s.team_ct_name || 'CT');
    setText('series-name-t', s.team_t_name || 'T');
    setText('score-ct', s.ct || 0);
    setText('score-t', s.t || 0);
    const target = targetFor(s.format || 'BO3');
    setText('series-target', 'до ' + target);

    setText('series-map', s.map || '—');
    setText('round-ct', s.round_ct || 0);
    setText('round-t', s.round_t || 0);
    let winlimit = parseInt(latestSettings.mp_winlimit, 10);
    if (isNaN(winlimit)) winlimit = parseInt(s.round_winlimit || 0, 10) || 0;
    setText('round-target', winlimit > 0 ? 'до ' + winlimit + ' побед на карте' : 'без лимита побед');
    const roundHint = $('#round-hint');
    if (roundHint) {
      let msg = '';
      if (winlimit > 0) {
        if ((s.round_t || 0) >= winlimit) msg = 'T выигрывает карту!';
        else if ((s.round_ct || 0) >= winlimit) msg = 'CT выигрывает карту!';
      }
      roundHint.textContent = msg || 'Счёт раундов текущей карты обновляется автоматически из логов CS:S.';
    }

    const mapsEl = $('#series-maps');
    if (mapsEl) {
      const maps = s.maps || [];
      const labelCt = s.team_ct_name || 'CT';
      const labelT = s.team_t_name || 'T';
      mapsEl.innerHTML = maps.length
        ? '<span class="field-label">Сыгранные карты:</span>' + maps.map((m, i) =>
            '<span class="map-result ' + (m === 'ct' ? 'ct' : 't') + '">Карта ' + (i + 1) + ': ' + (m === 'ct' ? labelCt : labelT) + '</span>'
          ).join('')
        : '';
    }

    const hint = $('#series-hint');
    const winner = s.winner || seriesWinner(s);
    if (hint) {
      let msg = '';
      if (winner) {
        const winnerName = winner === 'ct' ? (s.team_ct_name || 'CT') : (s.team_t_name || 'T');
        msg = winnerName + ' побеждает в серии! Матч остановлен — игроки в наблюдателях.';
      }
      hint.textContent = msg;
    }
    $$('[data-series-add]').forEach(btn => { btn.disabled = !!winner; });

    const botsEnabled = $('#bots-enabled');
    const botsPerTeam = $('#bots-per-team');
    const botsOn = !!(s.bots_enabled && (s.bots_per_team || 0) > 0);
    if (botsEnabled) botsEnabled.checked = !!s.bots_enabled;
    if (botsPerTeam && document.activeElement !== botsPerTeam) {
      botsPerTeam.value = s.bots_per_team == null ? 1 : s.bots_per_team;
    }
    setText('bots-badge', botsOn ? 'вкл' : 'выкл');
    const botsHint = $('#bots-hint');
    if (botsHint) {
      botsHint.textContent = botsOn
        ? 'Включены: по ' + s.bots_per_team + ' ботов в каждой команде.'
        : 'Выключено — боты на сервере не используются.';
    }
  }

  async function saveSeries(patch) {
    try {
      const data = await api('/api/series', { method: 'POST', body: patch });
      renderSeries(data);
    } catch (e) { toast('Ошибка: ' + e.message, 'err'); }
  }

  const fmtSelect = $('#series-format');
  if (fmtSelect) fmtSelect.addEventListener('change', () => saveSeries({ format: fmtSelect.value }));
  const nameInput = $('#series-name');
  if (nameInput) nameInput.addEventListener('change', () => saveSeries({ name: nameInput.value }));
  $$('[data-series-add]').forEach(btn => btn.addEventListener('click', () => {
    saveSeries({ add_map: btn.dataset.seriesAdd });
  }));
  const seriesReset = $('#series-reset');
  if (seriesReset) seriesReset.addEventListener('click', () => {
    if (!confirm('Сбросить счёт серии?')) return;
    saveSeries({ reset: true });
  });
  const botsApply = $('#bots-apply');
  if (botsApply) botsApply.addEventListener('click', async () => {
    const enabledEl = $('#bots-enabled');
    const perEl = $('#bots-per-team');
    const enabled = !!(enabledEl && enabledEl.checked);
    let per = parseInt(perEl ? perEl.value : '0', 10);
    if (isNaN(per)) per = 0;
    per = Math.max(0, Math.min(5, per));
    if (perEl) perEl.value = per;
    if (enabled && per < 1) {
      toast('Укажите количество ботов в команде (1–5)', 'err');
      return;
    }
    try {
      const data = await api('/api/series/bots', { method: 'POST', body: { enabled, per_team: per } });
      if (data.series) renderSeries(data.series);
      toast(enabled && per > 0 ? ('Боты добавлены: по ' + per + ' в CT и T') : 'Боты выключены', 'ok');
    } catch (e) { toast('Ошибка: ' + e.message, 'err'); }
  });

  // ---------- tournament win notification ----------
  // Модальное уведомление о победе в турнире. Закрывается только кнопкой
  // «Оглашено — закрыть»: без таймера, Escape и клика по фону.
  let activeWinNotice = null;

  function renderTournamentWinNotification(notice) {
    const modal = $('#tournament-win-modal');
    if (!modal) return;
    activeWinNotice = notice && notice.winner ? notice : null;
    if (!activeWinNotice) {
      modal.hidden = true;
      document.body.classList.remove('win-notice-open');
      return;
    }
    const winner = activeWinNotice.winner === 'ct' ? 'ct' : 't';
    const labelCt = activeWinNotice.team_ct_name || 'CT';
    const labelT = activeWinNotice.team_t_name || 'T';
    const winnerLabel = winner === 'ct' ? labelCt : labelT;
    const winnerEl = $('#win-notice-winner');
    if (winnerEl) {
      winnerEl.innerHTML = 'Побеждает команда ' +
        '<span class="team-pill ' + winner + '">' + esc(winnerLabel) + '</span>';
    }
    setText('win-notice-score', (activeWinNotice.ct || 0) + ' : ' + (activeWinNotice.t || 0));
    const meta = [activeWinNotice.name || '', activeWinNotice.format || ''].filter(Boolean).join(' · ');
    setText('win-notice-meta', meta);
    const mapsEl = $('#win-notice-maps');
    if (mapsEl) {
      mapsEl.innerHTML = (activeWinNotice.maps || []).map((m, i) =>
        '<span class="map-result ' + (m === 'ct' ? 'ct' : 't') + '">Карта ' + (i + 1) + ': ' +
        esc(m === 'ct' ? labelCt : labelT) + '</span>'
      ).join('');
    }
    modal.hidden = false;
    document.body.classList.add('win-notice-open');
  }

  async function loadTournamentWinNotification() {
    try {
      const data = await api('/api/series/notification');
      renderTournamentWinNotification(data.notification || null);
    } catch (e) { /* уведомление придёт по Socket.IO */ }
  }

  const winNoticeAck = $('#tournament-win-ack');
  if (winNoticeAck) winNoticeAck.addEventListener('click', async () => {
    if (!activeWinNotice) return;
    winNoticeAck.disabled = true;
    try {
      const data = await api('/api/series/notification/ack', {
        method: 'POST',
        body: { id: activeWinNotice.id },
      });
      if (data.closed) {
        renderTournamentWinNotification(null);
        toast('Уведомление о победе закрыто', 'ok');
      } else {
        renderTournamentWinNotification(data.notification || null);
      }
    } catch (e) {
      toast('Ошибка: ' + e.message, 'err');
    } finally {
      winNoticeAck.disabled = false;
    }
  });

  loadTournamentWinNotification();

  // ---------- league integration ----------
  let latestLeague = null;

  function leagueTime(ts) {
    if (!ts) return '—';
    const d = new Date(Number(ts) * 1000);
    if (isNaN(d.getTime())) return '—';
    return d.toLocaleTimeString('ru-RU', { hour: '2-digit', minute: '2-digit', second: '2-digit' });
  }

  function leagueTeamName(teams, key) {
    const t = (teams || {})[key] || {};
    return (t.name || (key === 'a' ? 'Команда A' : 'Команда B'));
  }

  function renderLeagueMatch(m, extra) {
    if (!m || !m.match) return '';
    const match = m.match || {};
    const tour = m.tournament || {};
    const teams = m.teams || {};
    const series = m.series || {};
    const nameA = leagueTeamName(teams, 'a');
    const nameB = leagueTeamName(teams, 'b');
    const tagA = (teams.a || {}).tag || '';
    const tagB = (teams.b || {}).tag || '';
    const maps = (m.maps || []).slice().sort((a, b) => (a.mapNumber || 0) - (b.mapNumber || 0));
    const rows = maps.map(map => {
      const scoreA = Number(map.scoreA || 0);
      const scoreB = Number(map.scoreB || 0);
      const winner = scoreA === scoreB ? '' : (scoreA > scoreB ? 'a' : 'b');
      return '<div class="league-map-row">' +
        '<span class="mono">Карта ' + esc(map.mapNumber) + '</span>' +
        '<span>' + esc(map.mapName || '—') + '</span>' +
        '<span class="mono' + (winner === 'a' ? ' league-win' : '') + '">' + scoreA + '</span>' +
        '<span class="muted">:</span>' +
        '<span class="mono' + (winner === 'b' ? ' league-win' : '') + '">' + scoreB + '</span>' +
        '<span class="muted mono">' + esc(map.sideA || '') + '/' + esc(map.sideB || '') + '</span>' +
      '</div>';
    }).join('');
    let currentHtml = '';
    if (extra && extra.current_map) {
      const cm = extra.current_map;
      const sideA = cm.sideA || 'CT';
      const sideB = cm.sideB || 'T';
      currentHtml = '<div class="league-current-map">' +
        '<span class="field-label">Текущая карта</span>' +
        '<div><b>#' + esc(cm.mapNumber) + '</b> · <span class="mono">' + esc(cm.mapName || 'ожидание загрузки') + '</span></div>' +
        '<div class="muted">' + esc(nameA) + ' — <b>' + esc(sideA) + '</b> · ' +
        esc(nameB) + ' — <b>' + esc(sideB) + '</b></div>' +
      '</div>';
    }
    const sideDraw = (m.sideDraw || []).map(item =>
      '<span class="league-side-chip mono">#' + esc(item.mapNumber) + ' A:' + esc(item.sideA) + ' B:' + esc(item.sideB) + '</span>'
    ).join('');
    return '<div class="league-match-head">' +
        '<div><b>' + esc(nameA) + '</b>' + (tagA ? ' <span class="muted">' + esc(tagA) + '</span>' : '') +
        ' <span class="league-vs">vs</span> <b>' + esc(nameB) + '</b>' +
        (tagB ? ' <span class="muted">' + esc(tagB) + '</span>' : '') + '</div>' +
        '<div class="muted">' + esc(tour.name || '') +
        (tour.roundLabel ? ' · ' + esc(tour.roundLabel) : '') +
        ' · Bo' + esc(match.bestOf || '?') + ' (до ' + esc(match.mapsToWin || '?') + ' карт)</div>' +
      '</div>' +
      '<div class="league-score-line">' +
        '<span class="league-score">' + esc(series.mapsWonA || 0) + '</span>' +
        '<span class="muted">:</span>' +
        '<span class="league-score">' + esc(series.mapsWonB || 0) + '</span>' +
        '<span class="muted">· карт принято: ' + esc(series.reportedMaps || 0) + '</span>' +
        (series.finished ? '<span class="badge ok">серия завершена</span>' : '') +
      '</div>' +
      (rows ? '<div class="league-maps">' + rows + '</div>' : '') +
      currentHtml +
      (sideDraw ? '<div class="league-sides"><span class="field-label">Жеребьёвка сторон</span>' + sideDraw + '</div>' : '');
  }

  function renderLeagueRoster(accounts) {
    if (!accounts || !accounts.length) return '';
    const rows = accounts.map(a => {
      const side = a.side === 'CT' ? 'ct' : 't';
      const name = a.name || a.nickname || '—';
      const nick = a.nickname && a.nickname !== name ? ' <span class="muted">(' + esc(a.nickname) + ')</span>' : '';
      return '<tr>' +
        '<td><span class="team-pill ' + side + '">' + esc(a.side || '—') + '</span> ' +
          '<span class="muted">' + (a.teamKey === 'a' ? 'A' : 'B') + '</span></td>' +
        '<td class="pname">' + esc(name) + nick + '</td>' +
        '<td class="mono">' + esc(a.steamid || a.externalId || '—') + '</td>' +
        '<td class="mono">' + esc(a.password || '—') + '</td>' +
        '<td>' + (a.created ? '<span class="badge ok">добавлен</span>' : '<span class="badge">уже был</span>') + '</td>' +
        '<td><div class="row-actions">' +
          '<button class="btn small ghost" type="button" data-reg-copy="' + esc(a.password || '') + '">Копировать</button>' +
          '<button class="btn small" type="button" data-league-regen="' + esc(a.id || '') + '">Сменить пароль</button>' +
        '</div></td>' +
      '</tr>';
    }).join('');
    return '<div class="league-roster">' +
      '<div class="card-head"><h3>Игроки матча и пароли входа</h3>' +
        '<span class="badge ok">' + accounts.length + '</span></div>' +
      '<p class="muted">Игроки добавлены в локальный реестр входа: в игре нужно ввести ' +
        '<code>!login &lt;пароль&gt;</code>. Команда CT/T выставлена по жеребьёвке текущей карты. ' +
        'Пароль можно скопировать или сменить здесь же / во вкладке «Игроки».</p>' +
      '<div class="table-wrap"><table class="players-table">' +
        '<thead><tr><th>Сторона</th><th>Игрок</th><th>SteamID</th><th>Пароль</th><th>Статус</th><th>Действия</th></tr></thead>' +
        '<tbody>' + rows + '</tbody>' +
      '</table></div>' +
    '</div>';
  }

  function renderLeague(data) {
    if (!data) return;
    latestLeague = data;
    const cfg = data.config || {};
    const urlEl = $('#league-api-url');
    const tokenEl = $('#league-token');
    const enabledEl = $('#league-enabled');
    const autoClaimEl = $('#league-auto-claim');
    const autoApplyEl = $('#league-auto-apply');
    if (urlEl && document.activeElement !== urlEl) urlEl.value = cfg.api_url || '';
    if (tokenEl && document.activeElement !== tokenEl) tokenEl.value = cfg.token || '';
    if (enabledEl) enabledEl.checked = !!cfg.enabled;
    if (autoClaimEl) autoClaimEl.checked = !!cfg.auto_claim;
    if (autoApplyEl) autoApplyEl.checked = !!cfg.auto_apply_match;

    const badge = $('#league-conn-badge');
    if (badge) {
      badge.textContent = data.connected ? 'подключено' : (cfg.enabled ? 'нет связи' : 'выключено');
      badge.className = 'badge ' + (data.connected ? 'ok' : (cfg.enabled ? 'warn' : ''));
    }
    const me = data.me || {};
    const info = $('#league-conn-info');
    if (info) {
      const parts = [];
      if (me.name) parts.push('Сервер: ' + me.name);
      if (me.game && me.game.name) parts.push('Игра: ' + me.game.name);
      if (data.last_sync) parts.push('Синхр.: ' + leagueTime(data.last_sync));
      if (data.last_error) parts.push('Ошибка: ' + data.last_error);
      info.textContent = parts.join(' · ');
    }

    const activeEl = $('#league-active');
    const matchBadge = $('#league-match-badge');
    const hbBtn = $('#league-heartbeat');
    const releaseBtn = $('#league-release');
    const syncPlayersBtn = $('#league-sync-players');
    const active = data.active_match;
    if (activeEl) {
      if (active) {
        activeEl.innerHTML = renderLeagueMatch(active, data) + renderLeagueRoster(data.roster_accounts || []);
      } else if (data.last_match) {
        activeEl.innerHTML = '<p class="muted">Последний завершённый матч:</p>' + renderLeagueMatch(data.last_match, null);
      } else {
        activeEl.innerHTML = '<p class="muted">Активного матча нет.</p>';
      }
    }
    if (matchBadge) {
      if (active) {
        const st = ((active.match || {}).status) || 'LIVE';
        matchBadge.textContent = st;
        matchBadge.className = 'badge ' + (st === 'LIVE' ? 'ok' : '');
      } else {
        matchBadge.textContent = '—';
        matchBadge.className = 'badge';
      }
    }
    if (hbBtn) hbBtn.disabled = !active;
    if (releaseBtn) releaseBtn.disabled = !active;
    if (syncPlayersBtn) syncPlayersBtn.disabled = !active;

    const ready = data.ready_matches || [];
    setText('league-ready-count', ready.length);
    const readyEl = $('#league-ready');
    if (readyEl) {
      if (!ready.length) {
        readyEl.innerHTML = '<p class="muted">Нет готовых матчей.</p>';
      } else {
        readyEl.innerHTML = ready.map(m => {
          const teams = m.teams || {};
          const nameA = leagueTeamName(teams, 'a');
          const nameB = leagueTeamName(teams, 'b');
          const tour = m.tournament || {};
          const disabled = active ? ' disabled' : '';
          return '<div class="league-ready-row">' +
            '<div><b>' + esc(nameA) + '</b> vs <b>' + esc(nameB) + '</b>' +
              '<div class="muted">' + esc(tour.name || '') +
              (m.roundLabel ? ' · ' + esc(m.roundLabel) : '') +
              ' · Bo' + esc(m.bestOf || '?') + '</div></div>' +
            '<button class="btn small primary" type="button" data-league-claim="' + esc(m.id) + '"' + disabled + '>Забрать</button>' +
          '</div>';
        }).join('');
      }
    }

    const queue = data.queue || [];
    setText('league-queue-count', queue.length);
    const queueEl = $('#league-queue');
    if (queueEl) {
      if (!queue.length) {
        queueEl.innerHTML = '<p class="muted">Очередь пуста.</p>';
      } else {
        queueEl.innerHTML = queue.map(q => {
          const p = q.payload || {};
          const blocked = q.blocked ? '<span class="badge warn">ошибка</span>' : '<span class="badge">ожидает</span>';
          return '<div class="league-queue-row">' +
            '<div><b>Карта ' + esc(q.mapNumber) + '</b> · ' + esc(p.mapName || '—') +
              ' · <span class="mono">' + esc(p.scoreA) + ':' + esc(p.scoreB) + '</span>' +
              ' · <span class="muted">A ' + esc(p.sideA || '') + ' / B ' + esc(p.sideB || '') + '</span>' +
              ' · игроков: ' + esc((p.players || []).length) +
              '<div class="muted">попыток: ' + esc(q.attempts || 0) +
              (q.last_error ? ' · ' + esc(q.last_error) : '') + '</div></div>' +
            '<div class="row-actions">' + blocked +
              '<button class="btn small" type="button" data-league-retry="' + esc(q.id) + '">Повторить</button>' +
              '<button class="btn small danger" type="button" data-league-discard="' + esc(q.id) + '">Удалить</button>' +
            '</div></div>';
        }).join('');
      }
    }

    const logEl = $('#league-log');
    if (logEl) {
      const rows = (data.log || []).slice().reverse();
      if (!rows.length) {
        logEl.innerHTML = '<p class="muted">Событий пока нет.</p>';
      } else {
        logEl.innerHTML = rows.map(item =>
          '<div class="league-log-row ' + esc(item.level || 'info') + '">' +
            '<span class="mono muted">' + esc(item.time || '') + '</span>' +
            '<span>' + esc(item.text || '') + '</span>' +
          '</div>'
        ).join('');
      }
    }
  }

  async function loadLeague() {
    if (!$('#panel-league')) return;
    try {
      renderLeague(await api('/api/league'));
    } catch (e) { /* тихо */ }
  }

  const leagueForm = $('#league-config-form');
  if (leagueForm) leagueForm.addEventListener('submit', async (ev) => {
    ev.preventDefault();
    const urlEl = $('#league-api-url');
    const tokenEl = $('#league-token');
    const enabledEl = $('#league-enabled');
    const autoClaimEl = $('#league-auto-claim');
    const autoApplyEl = $('#league-auto-apply');
    try {
      const data = await api('/api/league/config', {
        method: 'POST',
        body: {
          api_url: urlEl ? urlEl.value.trim() : '',
          token: tokenEl ? tokenEl.value.trim() : '',
          enabled: !!(enabledEl && enabledEl.checked),
          auto_claim: !!(autoClaimEl && autoClaimEl.checked),
          auto_apply_match: !!(autoApplyEl && autoApplyEl.checked),
        },
      });
      renderLeague(data.league);
      toast('Настройки интеграции сохранены', 'ok');
    } catch (e) {
      toast('Ошибка: ' + e.message, 'err');
    }
  });

  const leagueTestBtn = $('#league-test');
  if (leagueTestBtn) leagueTestBtn.addEventListener('click', async () => {
    leagueTestBtn.disabled = true;
    try {
      const data = await api('/api/league/test', { method: 'POST', body: {} });
      renderLeague(data.league);
      toast('Подключение к лиге работает', 'ok');
    } catch (e) {
      toast('Ошибка подключения: ' + e.message, 'err');
      loadLeague();
    } finally {
      leagueTestBtn.disabled = false;
    }
  });

  const leagueRefreshBtn = $('#league-refresh');
  if (leagueRefreshBtn) leagueRefreshBtn.addEventListener('click', async () => {
    leagueRefreshBtn.disabled = true;
    try {
      renderLeague(await api('/api/league/refresh', { method: 'POST', body: {} }));
      toast('Состояние интеграции обновлено', 'ok');
    } catch (e) {
      toast('Ошибка: ' + e.message, 'err');
    } finally {
      leagueRefreshBtn.disabled = false;
    }
  });

  const leagueHeartbeatBtn = $('#league-heartbeat');
  if (leagueHeartbeatBtn) leagueHeartbeatBtn.addEventListener('click', async () => {
    try {
      renderLeague(await api('/api/league/heartbeat', { method: 'POST', body: {} }));
      toast('Heartbeat отправлен', 'ok');
    } catch (e) {
      toast('Ошибка: ' + e.message, 'err');
    }
  });

  const leagueSyncPlayersBtn = $('#league-sync-players');
  if (leagueSyncPlayersBtn) leagueSyncPlayersBtn.addEventListener('click', async () => {
    leagueSyncPlayersBtn.disabled = true;
    try {
      renderLeague(await api('/api/league/players/sync', { method: 'POST', body: {} }));
      loadRegistry();
      toast('Игроки матча синхронизированы с реестром', 'ok');
    } catch (e) {
      toast('Ошибка: ' + e.message, 'err');
    } finally {
      if (latestLeague && latestLeague.active_match) leagueSyncPlayersBtn.disabled = false;
    }
  });

  const leagueReleaseBtn = $('#league-release');
  if (leagueReleaseBtn) leagueReleaseBtn.addEventListener('click', async () => {
    if (!confirm('Освободить активный матч на сайте?')) return;
    try {
      renderLeague(await api('/api/league/release', { method: 'POST', body: {} }));
      toast('Матч освобождён', 'ok');
    } catch (e) {
      toast('Ошибка: ' + e.message, 'err');
    }
  });

  document.addEventListener('click', async (ev) => {
    const claimBtn = ev.target.closest('[data-league-claim]');
    if (claimBtn) {
      const id = claimBtn.dataset.leagueClaim;
      if (!confirm('Забрать матч на этот сервер?')) return;
      claimBtn.disabled = true;
      try {
        renderLeague(await api('/api/league/claim', { method: 'POST', body: { match_id: id } }));
        toast('Матч забран', 'ok');
      } catch (e) {
        toast('Ошибка: ' + e.message, 'err');
        claimBtn.disabled = false;
        loadLeague();
      }
      return;
    }
    const retryBtn = ev.target.closest('[data-league-retry]');
    if (retryBtn) {
      try {
        renderLeague(await api('/api/league/queue/retry', {
          method: 'POST', body: { id: retryBtn.dataset.leagueRetry },
        }));
        toast('Повтор отправки запущен', 'ok');
      } catch (e) {
        toast('Ошибка: ' + e.message, 'err');
      }
      return;
    }
    const regenPwBtn = ev.target.closest('[data-league-regen]');
    if (regenPwBtn) {
      const playerId = regenPwBtn.dataset.leagueRegen;
      if (!playerId) return;
      regenPwBtn.disabled = true;
      try {
        const data = await api('/api/registry/password', {
          method: 'POST', body: { id: playerId, password: '' },
        });
        await loadLeague();
        toast('Новый пароль игрока ' + (data.player ? data.player.name : '') + ': ' + data.player.password, 'ok', 7000);
      } catch (e) {
        toast('Ошибка: ' + e.message, 'err');
        regenPwBtn.disabled = false;
      }
      return;
    }
    const discardBtn = ev.target.closest('[data-league-discard]');
    if (discardBtn) {
      if (!confirm('Удалить отчёт о карте из очереди?')) return;
      try {
        renderLeague(await api('/api/league/queue/discard', {
          method: 'POST', body: { id: discardBtn.dataset.leagueDiscard },
        }));
        toast('Отчёт удалён из очереди', 'ok');
      } catch (e) {
        toast('Ошибка: ' + e.message, 'err');
      }
      return;
    }
  });

  loadLeague();

  // initial settings load for visible tab
  let savedTab = 'overview';
  try { savedTab = localStorage.getItem('css_tab') || 'overview'; } catch (e) {}
  if (['match', 'server', 'league'].includes(savedTab)) switchTab(savedTab);
})();
