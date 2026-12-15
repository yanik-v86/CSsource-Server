#!/bin/bash
# Статус CS:S сервера LETSPLAY
cd "$(dirname "$0")"
echo "=== Статус контейнера CS:S LETSPLAY ==="
docker compose ps
echo ""
echo "Логи (последние 40 строк):"
docker compose logs --tail=40
