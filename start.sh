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

docker compose up -d --build
echo "--- waiting for ThingsBoard (1-3 minutes the first time)..."
wait_for "ThingsBoard" 300 curl -sf -o /dev/null http://localhost:8080/login || exit 1
wait_for "chat" 120 curl -sf -o /dev/null http://localhost:8765/status || { docker compose logs --tail 30 chat; exit 1; }
echo
echo "Everything on:"
echo "  ThingsBoard  http://localhost:8080   (dashboard \"Dobot Magician - assistant\")"
echo "  chat         http://localhost:8765/status"
echo "Bridge with the arm: Bridge button in the chat, or python bridge/dobot_bridge.py --device \"...\" --commands"
echo "  (to try without the arm: python bridge/emulated_dobot.py, then the bridge with --emulated)"
