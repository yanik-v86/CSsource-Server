#!/bin/bash
# Перезапуск CS:S сервера LETSPLAY
cd "$(dirname "$0")"
echo "=== Перезапуск контейнера CS:S LETSPLAY ==="
docker compose restart
echo "Сервер перезапущен."
