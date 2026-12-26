#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"
LOG_FILE="$ROOT/runtime/logs/backend_runtime.log"

echo "== health =="
cd "$ROOT"
"$ROOT/.venv-langgraph/bin/python" -B - <<'PY'
import json
from urllib.request import ProxyHandler, build_opener

from backend.config.settings import get_settings, load_env

# 进程存活不代表能做检测。沿用页面心跳，避免另写一套就绪判据。
load_env()
from backend.modules.inspection.pipeline import inspection_heartbeat

with build_opener(ProxyHandler({})).open("http://127.0.0.1:5000/health", timeout=5) as response:
    info = json.load(response)
print(f"Flask: {info.get('status')}  DB: {info.get('database')}  release: {info.get('release')}")
settings = get_settings()
same_config = (info.get("base_url"), info.get("model"), info.get("judge_model")) == (
    settings.base_url, settings.model, settings.judge_model
)
if not same_config:
    raise SystemExit("运行中的模型配置与磁盘不一致，不能用磁盘配置代替在线检查")

status = inspection_heartbeat()
states = {item["id"]: item["state"] for item in status["models"]}
print("  ".join(f"模型 {i}: {states.get(i, 'unknown')}" for i in (1, 2, 3)))
if info.get("status") != "running" or info.get("database") != "ready" or not info.get("configured"):
    raise SystemExit("后端或数据库未就绪")
if any(states.get(i) != "ready" for i in (1, 2, 3)):
    raise SystemExit("检测服务未就绪")
print("检测依赖就绪（未执行推理）")
PY

if [[ -n "${AUTH_TOKEN:-}" ]]; then
  echo
  echo "== protected endpoints =="
  curl -fsS \
    -H "Authorization: Bearer ${AUTH_TOKEN}" \
    'http://127.0.0.1:5000/history/inspections?page=1&page_size=1'
  echo
  curl -fsS \
    -H "Authorization: Bearer ${AUTH_TOKEN}" \
    'http://127.0.0.1:5000/monitor/inspection-stats?limit=5'
else
  echo
  echo "Protected endpoint checks skipped (set AUTH_TOKEN to enable)."
fi

echo
echo "== recent log =="
tail -n 40 "$LOG_FILE"
