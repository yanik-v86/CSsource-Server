FROM debian:bookworm-slim

LABEL maintainer="KIBERone"
LABEL description="Counter-Strike: Source LAN Server + Web Management"

ENV DEBIAN_FRONTEND=noninteractive

# 32-bit runtime for srcds (Source engine) + python for the web panel
RUN dpkg --add-architecture i386 && \
    apt-get update && \
    apt-get install -y --no-install-recommends \
      ca-certificates curl wget tar gzip unzip \
      lib32gcc-s1 lib32stdc++6 libc6-i386 \
      libcurl4:i386 zlib1g:i386 \
      python3 python3-pip \
    && rm -rf /var/lib/apt/lists/*

RUN useradd -m -s /bin/bash csserver && \
    mkdir -p /home/csserver/css-server && \
    chown -R csserver:csserver /home/csserver

WORKDIR /home/csserver
USER csserver

# SteamCMD + Counter-Strike: Source Dedicated Server (app 232330)
RUN mkdir -p /home/csserver/steamcmd && \
    cd /home/csserver/steamcmd && \
    curl -sSL https://steamcdn-a.akamaihd.net/client/installer/steamcmd_linux.tar.gz | tar zxf - && \
    ./steamcmd.sh +force_install_dir /home/csserver/css-server +login anonymous +app_update 232330 validate +quit

# Metamod:Source + SourceMod (нужны для sm_rename / sm_psay / sm_kteam)
ARG MMSOURCE_URL=https://github.com/alliedmodders/metamod-source/releases/download/1.12.0.1231/mmsource-1.12.0-git1231-linux.tar.gz
ARG SOURCEMOD_URL=https://github.com/alliedmodders/sourcemod/releases/download/1.12.0.7266/sourcemod-1.12.0-git7266-linux.tar.gz

COPY --chown=csserver:csserver server/sourcemod/kiberone_team.sp /tmp/kiberone_team.sp
COPY --chown=csserver:csserver server/sourcemod/kiberone_auth.sp /tmp/kiberone_auth.sp

RUN set -eux; \
    mkdir -p /tmp/mm /tmp/sm; \
    curl -sSL "$MMSOURCE_URL" | tar xz -C /tmp/mm; \
    curl -sSL "$SOURCEMOD_URL" | tar xz -C /tmp/sm; \
    mkdir -p /home/csserver/css-server/cstrike/addons; \
    cp -a /tmp/mm/addons/. /home/csserver/css-server/cstrike/addons/; \
    cp -a /tmp/sm/addons/. /home/csserver/css-server/cstrike/addons/; \
    cd /home/csserver/css-server/cstrike/addons/sourcemod/scripting; \
    ./spcomp /tmp/kiberone_team.sp -o../plugins/kiberone_team.smx; \
    ./spcomp /tmp/kiberone_auth.sp -o../plugins/kiberone_auth.smx; \
    rm -rf /tmp/mm /tmp/sm /tmp/kiberone_team.sp /tmp/kiberone_auth.sp

# Steam SDK for Source dedicated servers
RUN mkdir -p /home/csserver/.steam/sdk32 && \
    ln -sf /home/csserver/steamcmd/linux32/steamclient.so /home/csserver/.steam/sdk32/steamclient.so

# Project configs (also bind-mounted in docker-compose for live editing)
COPY --chown=csserver:csserver server/cstrike/cfg/ /home/csserver/css-server/cstrike/cfg/
COPY --chown=csserver:csserver server/cstrike/mapcycle.txt /home/csserver/css-server/cstrike/mapcycle.txt
COPY --chown=csserver:csserver server/cstrike/motd.txt /home/csserver/css-server/cstrike/motd.txt
COPY --chown=csserver:csserver server/cstrike/motd_text.txt /home/csserver/css-server/cstrike/motd_text.txt

# Web panel
COPY --chown=csserver:csserver web/ /home/csserver/web/
USER root
RUN pip3 install --no-cache-dir --break-system-packages -r /home/csserver/web/requirements.txt
USER csserver

RUN mkdir -p /home/csserver/css-server/cstrike/logs /home/csserver/web/state

EXPOSE 27015/udp 27015/tcp 18081/tcp

ENV IP=0.0.0.0
ENV PORT=27015
ENV MAXPLAYERS=20
ENV MAP=de_dust2
ENV SV_LAN=1
ENV RCON_HOST=127.0.0.1
ENV RCON_PORT=27015
# Секреты задаются через .env / docker-compose (см. .env.example)
ENV RCON_PASSWORD=change-me-rcon
ENV WEB_PORT=18081
ENV WEB_PASSWORD=change-me-web
ENV WEB_SECRET_KEY=change-me-secret
ENV GSLT=

COPY --chown=csserver:csserver docker-entrypoint.sh /home/csserver/docker-entrypoint.sh
RUN chmod +x /home/csserver/docker-entrypoint.sh

ENTRYPOINT ["/home/csserver/docker-entrypoint.sh"]
