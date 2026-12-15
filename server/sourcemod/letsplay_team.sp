#pragma semicolon 1
#pragma newdecls required

#include <sourcemod>

public Plugin myinfo =
{
    name = "LETSPLAY Team Manager",
    author = "LETSPLAY",
    description = "Force a player's team from the admin panel",
    version = "1.0.0",
    url = ""
};

public void OnPluginStart()
{
    LoadTranslations("common.phrases");
    RegAdminCmd("sm_kteam", Command_KTeam, ADMFLAG_SLAY,
        "sm_kteam <#userid|name> <ct|t|spec> — принудительно перевести игрока в команду");
}

public Action Command_KTeam(int client, int args)
{
    if (args < 2)
    {
        ReplyToCommand(client, "[LETSPLAY] usage: sm_kteam <#userid|name> <ct|t|spec>");
        return Plugin_Handled;
    }

    char targetArg[64];
    char teamArg[16];
    GetCmdArg(1, targetArg, sizeof(targetArg));
    GetCmdArg(2, teamArg, sizeof(teamArg));

    int team;
    if (StrEqual(teamArg, "ct", false) || StrEqual(teamArg, "3", false))
    {
        team = 3; // CS:S: 1 = spectators, 2 = T, 3 = CT
    }
    else if (StrEqual(teamArg, "t", false) || StrEqual(teamArg, "2", false))
    {
        team = 2;
    }
    else if (StrEqual(teamArg, "spec", false) || StrEqual(teamArg, "spectate", false) || StrEqual(teamArg, "1", false))
    {
        team = 1;
    }
    else
    {
        ReplyToCommand(client, "[LETSPLAY] team must be ct, t or spec");
        return Plugin_Handled;
    }

    char targetName[MAX_TARGET_LENGTH];
    int targets[MAXPLAYERS];
    int count;
    bool tn_is_ml;

    count = ProcessTargetString(
        targetArg,
        client,
        targets,
        sizeof(targets),
        COMMAND_FILTER_CONNECTED,
        targetName,
        sizeof(targetName),
        tn_is_ml
    );

    if (count <= 0)
    {
        ReplyToTargetError(client, count);
        return Plugin_Handled;
    }

    for (int i = 0; i < count; i++)
    {
        int target = targets[i];
        if (target <= 0 || target > MaxClients || !IsClientInGame(target))
        {
            continue;
        }
        ChangeClientTeam(target, team);
    }

    ReplyToCommand(client, "[LETSPLAY] team changed: %s", targetName);
    return Plugin_Handled;
}
