#!/bin/bash
# Статус CS:S сервера KIBERone
cd "$(dirname "$0")"
echo "=== Статус контейнера CS:S KIBERone ==="
docker compose ps
echo ""
echo "Логи (последние 40 строк):"
docker compose logs --tail=40
