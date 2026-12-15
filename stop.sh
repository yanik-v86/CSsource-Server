#!/bin/bash
# Остановка CS:S сервера LETSPLAY
cd "$(dirname "$0")"
echo "=== Остановка контейнера CS:S LETSPLAY ==="
docker compose down
echo "Сервер остановлен."
