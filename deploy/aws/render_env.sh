#!/usr/bin/env bash
# Render /etc/spotify-ai/app.env from the instance's scoped SSM parameters.
# Run as root on the spotify-ai EC2 instance on a fresh box: it replaces
# app.env wholesale, so anything added afterwards (LLM_*, the LiteLLM rails,
# configure-llm-env.sh's output) has to be re-applied by that script.
#
# Never prints values.
set -euo pipefail

REGION=eu-north-1
PREFIX=/spotify-ai/app/
OUT=/etc/spotify-ai/app.env
TMP=$(mktemp)
trap 'rm -f "$TMP"' EXIT

mkdir -p /etc/spotify-ai
chmod 700 /etc/spotify-ai

aws ssm get-parameters-by-path \
  --region "$REGION" \
  --path "$PREFIX" \
  --recursive \
  --with-decryption \
  --output json > "$TMP"

python3 - "$TMP" "$OUT" <<'PY'
import json, shlex, sys
src, dest = sys.argv[1:]
d = json.load(open(src))
rows = []
for p in sorted(d["Parameters"], key=lambda x: x["Name"]):
    key = p["Name"].rsplit("/", 1)[-1]
    rows.append(f"{key}={shlex.quote(p['Value'])}")
open(dest, "w").write("\n".join(rows) + "\n")
print(f"rendered {len(rows)} parameters -> {dest}")
PY

# The service-account document is mounted separately; do not put its multiline
# JSON into Docker's line-oriented --env-file.  Remove the complete shell-quoted
# multiline assignment, not just its first line.
python3 - "$OUT" <<'PY'
import sys
p = sys.argv[1]
rows = open(p).read().splitlines()
out, skipping = [], False
for row in rows:
    if not skipping and row.startswith("GOOGLE_SERVICE_ACCOUNT_JSON="):
        skipping = True
        # shlex.quote wraps this JSON in single quotes; a one-line value also
        # starts+ends with quotes and is complete immediately.
        value = row.split("=", 1)[1]
        if value.startswith("'") and value.endswith("'") and len(value) > 1:
            skipping = False
        continue
    if skipping:
        if row.endswith("'"):
            skipping = False
        continue
    out.append(row)
open(p, "w").write("\n".join(out) + "\n")
PY

# Database settings live in a separate path so they can rotate independently.
for key in host name user password; do
  val=$(aws ssm get-parameter --region "$REGION" --name "/spotify-ai/db/$key" --with-decryption \
    --query Parameter.Value --output text)
  case "$key" in
    host) env_key=RDS_HOST ;;
    name) env_key=RDS_DB ;;
    user) env_key=RDS_USER ;;
    password) env_key=RDS_PASSWORD ;;
  esac
  python3 - "$OUT" "$env_key" "$val" <<'PY'
import shlex, sys
p, k, v = sys.argv[1:]
with open(p, "a") as f:
    f.write(f"{k}={shlex.quote(v)}\n")
PY
done
cat >> "$OUT" <<'EOF'
RDS_PORT=5432
RDS_REGION=eu-north-1
DB_POOL_SIZE=5
DB_MAX_OVERFLOW=5
PORT=8000
GOOGLE_APPLICATION_CREDENTIALS=/run/secrets/google.json
# The runtime LLM selection (llm.json) lives on a mounted volume so a container
# restart keeps the model the operator picked in the chat panel.
RUNTIME_DIR=/var/lib/spotify-ai/runtime
EOF
chmod 600 "$OUT"

# Google SDK expects a JSON file, not an env blob.
val=$(aws ssm get-parameter --region "$REGION" --name "${PREFIX}GOOGLE_SERVICE_ACCOUNT_JSON" \
  --with-decryption --query Parameter.Value --output text)
printf '%s' "$val" > /etc/spotify-ai/google.json
# The container runs as uid 1000 (`app`); root-only 600 would be unreadable.
chown 1000:1000 /etc/spotify-ai/google.json
chmod 600 /etc/spotify-ai/google.json

# runtime_dir is written by the UI (llm.json, mode 0600) as uid 1000.
install -d -m 0700 -o 1000 -g 1000 /var/lib/spotify-ai/runtime

echo "ready: $(wc -l < "$OUT") env lines; google.json $(wc -c < /etc/spotify-ai/google.json) bytes"
