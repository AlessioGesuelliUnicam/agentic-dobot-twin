#!/bin/bash
# Starts everything for the DT of the Dobot: Ollama (app on the Mac, for the GPU), Docker Desktop, then
# ThingsBoard and the chat (docker compose). The bridge with the arm is started apart (dobot_bridge.py).
#
#   cd kit_dobot && bash start.sh
#   docker compose stop            # to stop ThingsBoard and the chat (Ollama stays open)
cd "$(dirname "$0")"

wait_for() {   # $1 = what, $2 = seconds, $3... = command that succeeds when ready
  local what="$1" max="$2"; shift 2
  for i in $(seq 1 "$max"); do "$@" >/dev/null 2>&1 && return 0; sleep 1; done
  echo "!! $what is not ready after $max s"; return 1
}

if ! curl -s -o /dev/null http://localhost:11434/api/tags; then
  echo "--- opening Ollama"; open -a Ollama
  wait_for "Ollama" 60 curl -s -o /dev/null http://localhost:11434/api/tags || exit 1
fi
echo "Ollama: ready"

if ! docker info >/dev/null 2>&1; then
  echo "--- opening Docker Desktop"; open -a Docker
  wait_for "Docker" 180 docker info || exit 1
fi
echo "Docker: ready"

# 1 Dec: the service that starts the bridge from the chat (the USB port is seen only on the Mac, not in Docker)
if ! curl -s -o /dev/null http://127.0.0.1:8766/; then
  echo "--- starting the service of the bridge (bridge/bridge_service.py)"
  mkdir -p results
  nohup .venv/bin/python bridge/bridge_service.py >> results/bridge_service.log 2>&1 &
  wait_for "bridge service" 15 curl -sf -o /dev/null http://127.0.0.1:8766/ || exit 1
fi
echo "Bridge service: ready (Bridge button in the chat)"

# First start: an empty database must be created by ThingsBoard (tables and the demo accounts, among them
# tenant@thingsboard.org), as in the official guide; then the limit of 5 calculated fields per entity is raised
docker compose up -d postgres
wait_for "PostgreSQL" 60 docker compose exec -T postgres pg_isready -U postgres -d thingsboard || exit 1
first_start=""
if [ -z "$(docker compose exec -T postgres psql -U postgres -d thingsboard -tAc "select to_regclass('public.tb_user')")" ]; then
  echo "--- first start: creating the database of ThingsBoard with the demo accounts (a few minutes)"
  docker compose run --rm -e INSTALL_TB=true -e LOAD_DEMO=true thingsboard-ce || exit 1
  first_start=1
fi

docker compose up -d --build
echo "--- waiting for ThingsBoard (1-3 minutes the first time)..."
wait_for "ThingsBoard" 300 curl -sf -o /dev/null http://localhost:8080/login || exit 1
if [ -n "$first_start" ]; then
  echo "--- first start: limit of the calculated fields per entity raised to 10 (the twin of the Dobot needs 8)"
  .venv/bin/python common/raise_cf_limit.py || echo "!! limit not raised: run python common/raise_cf_limit.py"
fi
wait_for "chat" 120 curl -sf -o /dev/null http://localhost:8765/status || { docker compose logs --tail 30 chat; exit 1; }
echo
echo "Everything on:"
echo "  ThingsBoard  http://localhost:8080   (dashboard \"Dobot Magician - assistant\")"
echo "  chat         http://localhost:8765/status"
echo "Bridge with the arm: Bridge button in the chat, or python bridge/dobot_bridge.py --device \"...\" --commands"
