#!/bin/bash
# Перезапуск CS:S сервера KIBERone
cd "$(dirname "$0")"
echo "=== Перезапуск контейнера CS:S KIBERone ==="
docker compose restart
echo "Сервер перезапущен."
