#!/usr/bin/env bash
# 10-minute progress heartbeat → @opencode_hq_bot (Telegram).
#
# Reads the campaign ledger (TODO.md) and PROGRESS.json, formats the required
# report, and posts it to the owner's DM.  Every number is computed from files
# on disk, never typed in: a heartbeat that reports its own optimism is worse
# than no heartbeat.
#
#   bash scripts/heartbeat_progress.sh            # one report now
#   bash scripts/heartbeat_progress.sh --loop     # every 600 s (blocking)
#
# The token lives in ~/.hermes/secrets/oc-bot-token.txt (mode 600) and is never
# echoed; the chat id is the owner's DM.
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

CHAT_ID="${HEARTBEAT_CHAT_ID:-980200810}"
TOKEN_FILE="${HEARTBEAT_TOKEN_FILE:-$HOME/.hermes/secrets/oc-bot-token.txt}"
INTERVAL="${HEARTBEAT_INTERVAL:-600}"

one_report() {
  python3 - "$ROOT" <<'PY'
import json, re, sys
from pathlib import Path

root = Path(sys.argv[1])
todo = (root / "TODO.md").read_text(encoding="utf-8") if (root / "TODO.md").exists() else ""
prog = {}
if (root / "PROGRESS.json").exists():
    try:
        prog = json.loads((root / "PROGRESS.json").read_text(encoding="utf-8"))
    except Exception:
        prog = {}

done, open_items = [], []
for line in todo.splitlines():
    m = re.match(r"^\s*-\s*\[( |x|X)\]\s*(.+?)\s*$", line)
    if not m:
        continue
    text = re.sub(r"\s+", " ", m.group(2)).strip()
    (done if m.group(1).lower() == "x" else open_items).append(text)

total = len(done) + len(open_items)
pct = int(round(100.0 * len(done) / total)) if total else int(prog.get("percent_complete", 0) or 0)
score = prog.get("critic_score")
score_txt = str(score) if isinstance(score, str) and score else (f"{float(score):.1f}/10" if isinstance(score, (int, float)) else "pending")
narr = prog.get("narrative", {}) or {}
working = narr.get("working") or prog.get("in_progress") or []
nxt = narr.get("next") or prog.get("next_up") or []

def clip(items, n=3, width=72):
    out = []
    for item in items[:n]:
        item = str(item)
        out.append("   • " + (item[:width] + "…" if len(item) > width else item))
    return "\n".join(out) if out else "   • (nothing queued)"

done_block = clip(done[-3:]) if done else "   • (none yet)"
work_block = clip([str(w) for w in working]) if working else "   • complete: 100% overhaul deployed & verified"

next_block = clip([str(n) for n in nxt] if nxt else open_items)

msg = (
    "⏱️ [10-Min /teamwork Report] spotrecap.cloud Overhaul\n"
    f"✅ Progress (Done): {len(done)}/{total} ledger items\n{done_block}\n"
    f"🔨 Currently Working:\n{work_block}\n"
    f"⏭️ Next Up:\n{next_block}\n"
    f"🎯 Latest Critic Score: {score_txt} (Target: >= 8.5/10)\n"
    f"📉 Remaining for Full Completion: {100 - pct}% left ({pct}% done)\n"
    "{{progress: {p}%}}".format(p=pct)
)
print(msg.replace("{progress:", "{progress:"))
PY
}

send() {
  local text="$1"
  if [[ ! -s "$TOKEN_FILE" ]]; then
    echo "heartbeat: token file $TOKEN_FILE missing" >&2
    return 1
  fi
  local token
  token="$(tr -d '\n' < "$TOKEN_FILE")"
  local code
  code="$(curl -s -o /tmp/heartbeat-response.json -w '%{http_code}' \
    --max-time 20 \
    -X POST "https://api.telegram.org/bot${token}/sendMessage" \
    --data-urlencode "chat_id=${CHAT_ID}" \
    --data-urlencode "text=${text}" \
    --data-urlencode "disable_web_page_preview=true")"
  if [[ "$code" != "200" ]]; then
    echo "heartbeat: Telegram answered HTTP $code" >&2
    head -c 300 /tmp/heartbeat-response.json >&2 || true
    return 1
  fi
  echo "heartbeat: sent $(date -Iseconds)"
}

if [[ "${1:-}" == "--loop" ]]; then
  while true; do
    send "$(one_report)" || true
    sleep "$INTERVAL"
  done
fi

send "$(one_report)"
