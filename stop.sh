#!/bin/bash
# Остановка CS:S сервера KIBERone
cd "$(dirname "$0")"
echo "=== Остановка контейнера CS:S KIBERone ==="
docker compose down
echo "Сервер остановлен."
