#pragma semicolon 1
#pragma newdecls required

#include <sourcemod>
#include <sdktools>
#include <cstrike>

#define AUTH_CONFIG_FILE "configs/letsplay_auth.txt"
#define AUTH_INFO_KEY "letsplay_pw"
#define MAX_AUTH_ENTRIES 512

enum struct AuthEntry
{
    char password[65];
    char name[64];
    char team[8];
    char steamid[64];
}

AuthEntry g_Entries[MAX_AUTH_ENTRIES];
int g_EntryCount = 0;

bool g_Authed[MAXPLAYERS + 1];
char g_AuthedName[MAXPLAYERS + 1][64];
char g_AuthedTeam[MAXPLAYERS + 1][8];
char g_AuthedPassword[MAXPLAYERS + 1][65];
bool g_ForceName[MAXPLAYERS + 1];
float g_LastForceName[MAXPLAYERS + 1];

ConVar g_CvarRequire;
ConVar g_CvarHint;
ConVar g_CvarBuyGrace;
ConVar g_BuyTimeCvar;
ConVar g_ChatTimeCvar;

bool g_MatchEnded = false;
float g_ChatTimeSaved = -1.0;

bool g_BuyExtended = false;
float g_BuyOriginalTime = 0.0;
float g_BuyExtendedTime = 0.0;
Handle g_BuyRestoreTimer = null;

public Plugin myinfo =
{
    name = "LETSPLAY Player Auth",
    author = "LETSPLAY",
    description = "Логин игроков по уникальному паролю: выдаёт имя и команду",
    version = "1.0.0",
    url = ""
};

public void OnPluginStart()
{
    RegConsoleCmd("sm_login", Command_Login,
        "sm_login <пароль> — войти под закреплённым именем и попасть в свою команду");
    RegAdminCmd("sm_auth_reload", Command_Reload, ADMFLAG_RCON,
        "sm_auth_reload — перечитать список зарегистрированных игроков");
    RegAdminCmd("sm_matchend", Command_MatchEnd, ADMFLAG_RCON,
        "sm_matchend — остановить матч: перевести игроков в наблюдатели и убрать ботов");
    RegAdminCmd("sm_matchresume", Command_MatchResume, ADMFLAG_RCON,
        "sm_matchresume — снять блокировку матча и вернуть авторизованных игроков в команды");

    g_CvarRequire = CreateConVar("letsplay_auth_require", "0",
        "1 — держать игроков без логина в наблюдателях до ввода пароля",
        FCVAR_NONE, true, 0.0, true, 1.0);
    g_CvarHint = CreateConVar("letsplay_auth_hint", "1",
        "1 — показывать игроку подсказку про !login при входе",
        FCVAR_NONE, true, 0.0, true, 1.0);
    g_CvarBuyGrace = CreateConVar("letsplay_auth_buy_grace", "30",
        "Сколько секунд закупки гарантировать игроку после входа в команду (0 — выключить)",
        FCVAR_NONE, true, 0.0, true, 120.0);
    g_BuyTimeCvar = FindConVar("mp_buytime");
    g_ChatTimeCvar = FindConVar("mp_chattime");

    AutoExecConfig(true, "letsplay_auth");

    HookEvent("player_team", Event_PlayerTeam, EventHookMode_Post);
    HookEvent("round_start", Event_RoundReset, EventHookMode_PostNoCopy);
    HookEvent("round_end", Event_RoundReset, EventHookMode_PostNoCopy);

    LoadEntries();
}

public void OnMapStart()
{
    RestoreBuyTime();
    LoadEntries();
    if (g_MatchEnded)
    {
        ApplyMatchEndedState(false);
    }
}

public void OnMapEnd()
{
    RestoreBuyTime();
}

public void OnPluginEnd()
{
    RestoreBuyTime();
    RestoreChatTime();
}

public void OnClientConnected(int client)
{
    ResetClient(client);
}

public void OnClientDisconnect(int client)
{
    ResetClient(client);
}

void ResetClient(int client)
{
    if (client < 1 || client > MaxClients)
    {
        return;
    }
    g_Authed[client] = false;
    g_AuthedName[client][0] = '\0';
    g_AuthedTeam[client][0] = '\0';
    g_AuthedPassword[client][0] = '\0';
    g_ForceName[client] = false;
    g_LastForceName[client] = 0.0;
}

void ApplyIdentity(int client)
{
    if (client < 1 || client > MaxClients || !g_Authed[client])
    {
        return;
    }

    g_ForceName[client] = true;
    g_LastForceName[client] = GetGameTime();
    SetClientName(client, g_AuthedName[client]);
    g_ForceName[client] = false;
}

public void OnClientPutInServer(int client)
{
    // На смене карты SourceMod заново вызывает PutInServer для уже
    // подключённых игроков. Авторизацию сохраняем и заново применяем имя/команду.
    if (g_Authed[client])
    {
        CreateTimer(0.25, Timer_ApplyIdentity, GetClientUserId(client), TIMER_FLAG_NO_MAPCHANGE);
        return;
    }
    ResetClient(client);
    if (g_MatchEnded && !IsFakeClient(client))
    {
        CreateTimer(0.25, Timer_MatchSpec, GetClientUserId(client), TIMER_FLAG_NO_MAPCHANGE);
    }
}

public void OnClientPostAdminCheck(int client)
{
    if (client <= 0 || IsFakeClient(client))
    {
        return;
    }

    if (g_MatchEnded)
    {
        CreateTimer(0.1, Timer_MatchSpec, GetClientUserId(client), TIMER_FLAG_NO_MAPCHANGE);
    }

    TryAutoLogin(client);

    if (!g_Authed[client] && g_CvarHint.BoolValue && !g_MatchEnded)
    {
        CreateTimer(0.5, Timer_AuthHint, GetClientUserId(client), TIMER_FLAG_NO_MAPCHANGE);
    }

    if (!g_Authed[client] && g_CvarRequire.BoolValue && !g_MatchEnded)
    {
        CreateTimer(0.5, Timer_ForceSpec, GetClientUserId(client), TIMER_FLAG_NO_MAPCHANGE);
    }
}

public void OnClientSettingsChanged(int client)
{
    if (client <= 0 || client > MaxClients || IsFakeClient(client) || !IsClientInGame(client))
    {
        return;
    }

    if (g_ForceName[client])
    {
        return;
    }

    if (g_Authed[client])
    {
        char currentName[MAX_NAME_LENGTH];
        GetClientName(client, currentName, sizeof(currentName));
        if (!StrEqual(currentName, g_AuthedName[client], true))
        {
            // SetClientName сам вызывает OnClientSettingsChanged: без защиты
            // и паузы получается бесконечная рекурсия и переполнение стека.
            float now = GetGameTime();
            if (now - g_LastForceName[client] < 0.5)
            {
                return;
            }
            ApplyIdentity(client);
        }
        return;
    }

    // Игрок мог выполнить setinfo letsplay_pw "..." уже после подключения.
    TryAutoLogin(client);
}

public Action OnClientSayCommand(int client, const char[] command, const char[] sArgs)
{
    if (client <= 0 || client > MaxClients)
    {
        return Plugin_Continue;
    }
    if (!StrEqual(command, "say", false) && !StrEqual(command, "say_team", false))
    {
        return Plugin_Continue;
    }

    char text[256];
    strcopy(text, sizeof(text), sArgs);
    TrimString(text);

    int len = strlen(text);
    if (len >= 2 && text[0] == '"' && text[len - 1] == '"')
    {
        text[len - 1] = '\0';
        char unquoted[256];
        strcopy(unquoted, sizeof(unquoted), text[1]);
        strcopy(text, sizeof(text), unquoted);
        TrimString(text);
        len = strlen(text);
    }

    if (len == 0 || (text[0] != '!' && text[0] != '/' && StrContains(text, "sm_login", false) != 0))
    {
        return Plugin_Continue;
    }

    char token[32];
    int pos = 0;
    while (pos < len && text[pos] != ' ' && text[pos] != '\t' && pos < sizeof(token) - 1)
    {
        token[pos] = text[pos];
        pos++;
    }
    token[pos] = '\0';

    char cmd[32];
    if (token[0] == '!' || token[0] == '/')
    {
        strcopy(cmd, sizeof(cmd), token[1]);
    }
    else
    {
        strcopy(cmd, sizeof(cmd), token);
    }

    if (!StrEqual(cmd, "login", false) && !StrEqual(cmd, "auth", false) && !StrEqual(cmd, "sm_login", false))
    {
        return Plugin_Continue;
    }

    while (pos < len && (text[pos] == ' ' || text[pos] == '\t'))
    {
        pos++;
    }

    char password[128];
    strcopy(password, sizeof(password), text[pos]);
    TrimString(password);

    if (password[0] == '\0')
    {
        ReplyToCommand(client, "[LETSPLAY] Использование: !login <ваш пароль>");
        return Plugin_Stop; // не показываем пароль/команду в общем чате
    }

    AttemptAuth(client, password);
    return Plugin_Stop;
}

public Action Command_Login(int client, int args)
{
    if (client == 0)
    {
        ReplyToCommand(client, "[LETSPLAY] Команда доступна только игрокам");
        return Plugin_Handled;
    }

    if (args < 1)
    {
        ReplyToCommand(client, "[LETSPLAY] Использование: sm_login <пароль> (или в чате: !login <пароль>)");
        return Plugin_Handled;
    }

    char password[128];
    GetCmdArg(1, password, sizeof(password));
    TrimString(password);
    AttemptAuth(client, password);
    return Plugin_Handled;
}

public Action Command_Reload(int client, int args)
{
    int count = LoadEntries();
    RevokeDisabledClients();
    ReplyToCommand(client, "[LETSPLAY] Загружено игроков: %d", count);
    return Plugin_Handled;
}

void RevokeDisabledClients()
{
    for (int i = 1; i <= MaxClients; i++)
    {
        if (!IsClientInGame(i) || IsFakeClient(i) || !g_Authed[i])
        {
            continue;
        }

        bool allowed = false;
        for (int j = 0; j < g_EntryCount; j++)
        {
            if (StrEqual(g_Entries[j].password, g_AuthedPassword[i], true))
            {
                allowed = true;
                break;
            }
        }
        if (allowed)
        {
            continue;
        }

        g_Authed[i] = false;
        g_AuthedName[i][0] = '\0';
        g_AuthedTeam[i][0] = '\0';
        g_AuthedPassword[i][0] = '\0';
        g_ForceName[i] = false;

        PrintToChat(i, "[LETSPLAY] Ваш аккаунт отключён или заменён новым составом матча.");
        if (GetClientTeam(i) != 1)
        {
            ChangeClientTeam(i, 1);
        }
    }
}

void TryAutoLogin(int client)
{
    if (g_Authed[client])
    {
        return;
    }

    char password[128];
    if (!GetClientInfo(client, AUTH_INFO_KEY, password, sizeof(password)))
    {
        return;
    }
    TrimString(password);
    if (password[0] == '\0')
    {
        return;
    }

    AttemptAuth(client, password);
}

void AttemptAuth(int client, const char[] password)
{
    if (password[0] == '\0')
    {
        return;
    }

    int found = -1;
    for (int i = 0; i < g_EntryCount; i++)
    {
        if (StrEqual(g_Entries[i].password, password, true))
        {
            found = i;
            break;
        }
    }

    if (found == -1)
    {
        PrintToChat(client, "[LETSPLAY] Неверный пароль. Проверьте данные или обратитесь к администратору.");
        LogMessage("Auth failed: client %L tried unknown password", client);
        return;
    }

    if (g_Entries[found].steamid[0] != '\0' && !StrEqual(g_Entries[found].steamid, "*", false))
    {
        if (!SteamIdMatches(client, g_Entries[found].steamid))
        {
            PrintToChat(client, "[LETSPLAY] Этот пароль привязан к другому SteamID.");
            LogMessage("Auth failed: client %L SteamID mismatch for player %s", client, g_Entries[found].name);
            return;
        }
    }

    g_Authed[client] = true;
    strcopy(g_AuthedName[client], sizeof(g_AuthedName[]), g_Entries[found].name);
    strcopy(g_AuthedTeam[client], sizeof(g_AuthedTeam[]), g_Entries[found].team);
    strcopy(g_AuthedPassword[client], sizeof(g_AuthedPassword[]), g_Entries[found].password);

    LogMessage("Auth success: client %L -> \"%s\" (%s)", client, g_Entries[found].name, g_Entries[found].team);

    char teamLabel[8];
    if (StrEqual(g_Entries[found].team, "ct", false))
    {
        strcopy(teamLabel, sizeof(teamLabel), "CT");
    }
    else if (StrEqual(g_Entries[found].team, "t", false))
    {
        strcopy(teamLabel, sizeof(teamLabel), "T");
    }
    else
    {
        strcopy(teamLabel, sizeof(teamLabel), "SPEC");
    }

    PrintToChat(client, "[LETSPLAY] Вход выполнен: %s · команда %s", g_Entries[found].name, teamLabel);

    CreateTimer(0.25, Timer_ApplyIdentity, GetClientUserId(client), TIMER_FLAG_NO_MAPCHANGE);
}

Action Timer_ApplyIdentity(Handle timer, int userid)
{
    int client = GetClientOfUserId(userid);
    if (client <= 0 || client > MaxClients || !IsClientInGame(client) || !g_Authed[client])
    {
        return Plugin_Stop;
    }

    ApplyIdentity(client);

    if (g_MatchEnded)
    {
        if (GetClientTeam(client) != 1)
        {
            ChangeClientTeam(client, 1);
        }
        return Plugin_Stop;
    }

    int team = 1;
    if (StrEqual(g_AuthedTeam[client], "ct", false))
    {
        team = 3; // CS:S: 1 = spectators, 2 = T, 3 = CT
    }
    else if (StrEqual(g_AuthedTeam[client], "t", false))
    {
        team = 2;
    }

    if (GetClientTeam(client) != team)
    {
        if (team != 1)
        {
            ExtendBuyTimeForClient();
        }
        ChangeClientTeam(client, team);
    }

    return Plugin_Stop;
}

void RestoreChatTime()
{
    if (g_ChatTimeCvar != null && g_ChatTimeSaved >= 0.0)
    {
        g_ChatTimeCvar.SetFloat(g_ChatTimeSaved);
        g_ChatTimeSaved = -1.0;
    }
}

void ApplyMatchEndedState(bool announce)
{
    bool wasEnded = g_MatchEnded;
    g_MatchEnded = true;

    if (g_ChatTimeCvar != null)
    {
        if (g_ChatTimeSaved < 0.0)
        {
            g_ChatTimeSaved = g_ChatTimeCvar.FloatValue;
        }
        // Не даём движку быстро сменить карту после Intermission_Win_Limit.
        g_ChatTimeCvar.SetFloat(120.0);
    }

    ServerCommand("bot_kick");
    ServerCommand("bot_quota 0");
    ServerCommand("bot_join_after_player 1");

    for (int i = 1; i <= MaxClients; i++)
    {
        if (IsClientInGame(i) && !IsFakeClient(i) && GetClientTeam(i) != 1)
        {
            ChangeClientTeam(i, 1);
        }
    }

    if (announce && !wasEnded)
    {
        PrintToChatAll("[LETSPLAY] Матч завершён. Игроки переведены в наблюдатели.");
    }
}

void ResumeMatchState()
{
    g_MatchEnded = false;
    RestoreChatTime();

    for (int i = 1; i <= MaxClients; i++)
    {
        if (IsClientInGame(i) && !IsFakeClient(i) && g_Authed[i])
        {
            CreateTimer(0.25, Timer_ApplyIdentity, GetClientUserId(i), TIMER_FLAG_NO_MAPCHANGE);
        }
    }
}

public Action Command_MatchEnd(int client, int args)
{
    ApplyMatchEndedState(true);
    ReplyToCommand(client, "[LETSPLAY] Матч остановлен: игроки в наблюдателях, боты убраны.");
    return Plugin_Handled;
}

public Action Command_MatchResume(int client, int args)
{
    if (!g_MatchEnded)
    {
        ReplyToCommand(client, "[LETSPLAY] Матч не остановлен.");
        return Plugin_Handled;
    }

    ResumeMatchState();
    PrintToChatAll("[LETSPLAY] Матч возобновлён.");
    ReplyToCommand(client, "[LETSPLAY] Блокировка матча снята.");
    return Plugin_Handled;
}

Action Timer_MatchSpec(Handle timer, int userid)
{
    int client = GetClientOfUserId(userid);
    if (!g_MatchEnded || client <= 0 || client > MaxClients || !IsClientInGame(client) || IsFakeClient(client))
    {
        return Plugin_Stop;
    }

    if (GetClientTeam(client) != 1)
    {
        ChangeClientTeam(client, 1);
    }
    return Plugin_Stop;
}

void ExtendBuyTimeForClient()
{
    if (g_BuyTimeCvar == null || !g_CvarBuyGrace.BoolValue)
    {
        return;
    }

    float grace = g_CvarBuyGrace.FloatValue;
    if (grace <= 0.0)
    {
        return;
    }

    int rules = FindEntityByClassname(-1, "cs_gamerules");
    if (rules <= MaxClients)
    {
        return;
    }

    float roundStart = GetEntPropFloat(rules, Prop_Send, "m_fRoundStartTime");
    if (roundStart <= 0.0)
    {
        return;
    }

    float now = GetGameTime();
    float elapsed = now - roundStart;
    float currentBuy = g_BuyTimeCvar.FloatValue;
    float currentRemaining = currentBuy * 60.0 - elapsed;
    if (currentRemaining <= 0.0 || currentRemaining >= grace)
    {
        return;
    }

    // Если админ успел изменить mp_buytime, не перетираем его значение.
    if (g_BuyExtended && FloatAbs(currentBuy - g_BuyExtendedTime) > 0.001)
    {
        g_BuyExtended = false;
        g_BuyOriginalTime = currentBuy;
    }

    float baseBuy = g_BuyExtended ? g_BuyOriginalTime : currentBuy;
    // Не более grace секунд продления на один раунд (защита от абуза переподключениями).
    float maxBuy = baseBuy + grace / 60.0;
    float newBuy = (elapsed + grace) / 60.0;
    if (newBuy > maxBuy)
    {
        newBuy = maxBuy;
    }
    if (newBuy <= currentBuy + 0.0001)
    {
        return;
    }

    if (!g_BuyExtended)
    {
        g_BuyOriginalTime = currentBuy;
        g_BuyExtended = true;
    }
    g_BuyExtendedTime = newBuy;
    g_BuyTimeCvar.SetFloat(newBuy);

    if (g_BuyRestoreTimer != null)
    {
        delete g_BuyRestoreTimer;
    }
    float remaining = newBuy * 60.0 - elapsed;
    g_BuyRestoreTimer = CreateTimer(remaining + 0.05, Timer_RestoreBuyTime, _, TIMER_FLAG_NO_MAPCHANGE);
}

void RestoreBuyTime()
{
    if (g_BuyRestoreTimer != null)
    {
        delete g_BuyRestoreTimer;
        g_BuyRestoreTimer = null;
    }

    if (g_BuyExtended && g_BuyTimeCvar != null)
    {
        if (FloatAbs(g_BuyTimeCvar.FloatValue - g_BuyExtendedTime) < 0.001)
        {
            g_BuyTimeCvar.SetFloat(g_BuyOriginalTime);
        }
    }
    g_BuyExtended = false;
    g_BuyOriginalTime = 0.0;
    g_BuyExtendedTime = 0.0;
}

Action Timer_RestoreBuyTime(Handle timer)
{
    if (timer == g_BuyRestoreTimer)
    {
        g_BuyRestoreTimer = null;
    }
    RestoreBuyTime();
    return Plugin_Stop;
}

public Action Event_RoundReset(Event event, const char[] name, bool dontBroadcast)
{
    RestoreBuyTime();
    if (g_MatchEnded)
    {
        for (int i = 1; i <= MaxClients; i++)
        {
            if (IsClientInGame(i) && !IsFakeClient(i) && GetClientTeam(i) != 1)
            {
                ChangeClientTeam(i, 1);
            }
        }
    }
    return Plugin_Continue;
}

Action Timer_AuthHint(Handle timer, int userid)
{
    int client = GetClientOfUserId(userid);
    if (client <= 0 || client > MaxClients || !IsClientInGame(client) || IsFakeClient(client) || g_Authed[client])
    {
        return Plugin_Stop;
    }

    PrintToChat(client, "[LETSPLAY] Введите в чат: !login <ваш пароль> — сервер выдаст ваше имя и команду.");
    return Plugin_Stop;
}

Action Timer_ForceSpec(Handle timer, int userid)
{
    int client = GetClientOfUserId(userid);
    if (client <= 0 || client > MaxClients || !IsClientInGame(client) || IsFakeClient(client) || g_Authed[client])
    {
        return Plugin_Stop;
    }

    if (!g_CvarRequire.BoolValue)
    {
        return Plugin_Stop;
    }

    if (GetClientTeam(client) != 1)
    {
        ChangeClientTeam(client, 1);
    }
    PrintToChat(client, "[LETSPLAY] Сначала войдите: !login <ваш пароль>");
    return Plugin_Stop;
}

public Action Event_PlayerTeam(Event event, const char[] name, bool dontBroadcast)
{
    int client = GetClientOfUserId(event.GetInt("userid"));
    int team = event.GetInt("team");

    if (client <= 0 || client > MaxClients || !IsClientInGame(client) || IsFakeClient(client))
    {
        return Plugin_Continue;
    }

    if (g_MatchEnded && team != 1)
    {
        CreateTimer(0.05, Timer_MatchSpec, GetClientUserId(client), TIMER_FLAG_NO_MAPCHANGE);
        return Plugin_Continue;
    }

    if (!g_Authed[client] && g_CvarRequire.BoolValue && team != 1)
    {
        CreateTimer(0.1, Timer_ForceSpec, GetClientUserId(client), TIMER_FLAG_NO_MAPCHANGE);
    }
    return Plugin_Continue;
}

bool SteamIdMatches(int client, const char[] expected)
{
    char auth[64];
    AuthIdType types[3] = { AuthId_Steam2, AuthId_Steam3, AuthId_SteamID64 };
    for (int i = 0; i < sizeof(types); i++)
    {
        if (GetClientAuthId(client, types[i], auth, sizeof(auth), true) && StrEqual(auth, expected, false))
        {
            return true;
        }
    }
    return false;
}

int LoadEntries()
{
    g_EntryCount = 0;

    char path[PLATFORM_MAX_PATH];
    BuildPath(Path_SM, path, sizeof(path), AUTH_CONFIG_FILE);

    File file = OpenFile(path, "r");
    if (file == null)
    {
        LogMessage("Auth registry not found: %s", path);
        return 0;
    }

    char line[512];
    while (!file.EndOfFile() && file.ReadLine(line, sizeof(line)))
    {
        TrimString(line);
        if (line[0] == '\0' || line[0] == '#' || line[0] == '/')
        {
            continue;
        }

        char parts[4][128];
        int num = ExplodeString(line, "\t", parts, sizeof(parts), sizeof(parts[]));
        if (num < 3)
        {
            continue;
        }

        TrimString(parts[0]);
        TrimString(parts[1]);
        TrimString(parts[2]);
        if (num >= 4)
        {
            TrimString(parts[3]);
        }
        else
        {
            parts[3][0] = '\0';
        }

        if (parts[0][0] == '\0' || parts[1][0] == '\0')
        {
            continue;
        }

        for (int j = 0; parts[2][j] != '\0'; j++)
        {
            if (parts[2][j] >= 'A' && parts[2][j] <= 'Z')
            {
                parts[2][j] = view_as<char>(parts[2][j] + ('a' - 'A'));
            }
        }
        if (!StrEqual(parts[2], "ct", false) && !StrEqual(parts[2], "t", false)
            && !StrEqual(parts[2], "spec", false))
        {
            continue;
        }

        if (g_EntryCount >= MAX_AUTH_ENTRIES)
        {
            LogMessage("Auth registry is full (max %d entries)", MAX_AUTH_ENTRIES);
            break;
        }

        int idx = g_EntryCount;
        strcopy(g_Entries[idx].password, sizeof(g_Entries[].password), parts[0]);
        strcopy(g_Entries[idx].name, sizeof(g_Entries[].name), parts[1]);
        strcopy(g_Entries[idx].team, sizeof(g_Entries[].team), parts[2]);
        strcopy(g_Entries[idx].steamid, sizeof(g_Entries[].steamid), parts[3]);
        g_EntryCount++;
    }

    delete file;
    LogMessage("Loaded %d registered player(s) from %s", g_EntryCount, path);
    return g_EntryCount;
}
