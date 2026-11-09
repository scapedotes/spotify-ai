#!/usr/bin/env bash
# Install and run the Spotify AI app + scheduled jobs + memory sidecars on one
# EC2 host.  Assumes spotify-ai:local was built from the repo Dockerfile.
#
#   sudo deploy/aws/install_services.sh [--render]
#
# `--render` re-renders /etc/spotify-ai/app.env from SSM (fresh box only: it
# replaces the file, dropping anything added later).  Without it an existing
# app.env is left alone.
#
# Environment is passed to the containers as *variables* (`-e KEY`), not via
# `docker run --env-file`: docker's env-file parser does not strip shell quotes,
# so `shlex.quote`d values (anything containing $, space or quotes) arrived with
# their quotes intact and the app saw e.g. `'shougang77$$'` as the password.
# systemd sources /etc/spotify-ai/app.env shell-style, which strips them, and the
# wrapper forwards the resulting values with `-e`.
set -euo pipefail

cd /opt/spotify-ai
if [[ "${1:-}" == "--render" || ! -s /etc/spotify-ai/app.env ]]; then
  bash deploy/aws/render_env.sh
fi

# The runtime LLM choice (llm.json) has to survive container restarts and be
# writable by the image's uid 1000, so it lives on the host and is mounted in.
install -d -m 0700 -o 1000 -g 1000 /var/lib/spotify-ai/runtime

# ── the single entry point every unit uses ──────────────────────────────────
cat > /usr/local/bin/spotify-ai-run <<'EOF'
#!/usr/bin/env bash
# spotify-ai-run {web|memory|job <name>}
set -euo pipefail
set -a
# shellcheck disable=SC1091
. /etc/spotify-ai/app.env
set +a

env_args=()
while read -r line; do
  case "$line" in
    [A-Z]*=*) env_args+=(-e "${line%%=*}") ;;
  esac
done < /etc/spotify-ai/app.env

common=(--rm --network host "${env_args[@]}"
        -v /etc/spotify-ai/google.json:/run/secrets/google.json:ro
        -v /var/lib/spotify-ai/runtime:/var/lib/spotify-ai/runtime)

case "${1:-web}" in
  web)
    exec /usr/bin/docker run --name spotify-ai "${common[@]}" spotify-ai:local
    ;;
  memory)
    exec /usr/bin/docker run --name spotify-memory -e PORT=8081 "${common[@]}" \
      --entrypoint uvicorn spotify-ai:local \
      spotify_ai.ai.memory.service:app --host 127.0.0.1 --port 8081
    ;;
  job)
    shift
    exec /usr/bin/docker run "${common[@]}" --entrypoint spotify-ai \
      spotify-ai:local job "$@"
    ;;
  *)
    echo "usage: spotify-ai-run {web|memory|job <name>}" >&2
    exit 2
    ;;
esac
EOF
chmod 755 /usr/local/bin/spotify-ai-run

cat > /etc/systemd/system/spotify-ai.service <<'EOF'
[Unit]
Description=Spotify AI web application (Docker)
After=docker.service network-online.target
Wants=network-online.target
Requires=docker.service

[Service]
Type=simple
Restart=on-failure
RestartSec=10
ExecStartPre=-/usr/bin/docker rm -f spotify-ai
ExecStart=/usr/local/bin/spotify-ai-run web
ExecStop=/usr/bin/docker stop -t 30 spotify-ai
TimeoutStartSec=0

[Install]
WantedBy=multi-user.target
EOF

cat > /etc/systemd/system/spotify-memory.service <<'EOF'
[Unit]
Description=Spotify AI memory service (Docker)
After=docker.service network-online.target
Requires=docker.service

[Service]
Type=simple
Restart=on-failure
RestartSec=10
ExecStartPre=-/usr/bin/docker rm -f spotify-memory
ExecStart=/usr/local/bin/spotify-ai-run memory
ExecStop=/usr/bin/docker stop -t 30 spotify-memory
TimeoutStartSec=0

[Install]
WantedBy=multi-user.target
EOF

# ── jobs + schedules (parity with deploy/gcp/jobs.sh) ───────────────────────
for job in ingest enrich snapshots taste; do
  case "$job" in
    ingest)    cal="*:0/30" ;;
    enrich)    cal="hourly" ;;
    snapshots) cal="*-*-* 04:30:00 Europe/Stockholm" ;;
    taste)     cal="*-*-* 04:00:00 Europe/Stockholm" ;;
  esac
  cat > "/etc/systemd/system/spotify-ai-${job}.service" <<EOF
[Unit]
Description=Spotify AI ${job} job
After=network-online.target docker.service
Requires=docker.service

[Service]
Type=oneshot
ExecStart=/usr/local/bin/spotify-ai-run job ${job}
TimeoutStartSec=3600
EOF
  cat > "/etc/systemd/system/spotify-ai-${job}.timer" <<EOF
[Unit]
Description=Spotify AI ${job} schedule

[Timer]
OnCalendar=${cal}
Persistent=true
RandomizedDelaySec=30

[Install]
WantedBy=timers.target
EOF
done

# Hindsight runs on the same AWS instance, loopback-only, with persistent EC2
# storage.  Its own LLM rail reads scoped SSM values from app.env; never expose
# port 8888 publicly.
cat > /etc/systemd/system/spotify-hindsight.service <<'EOF'
[Unit]
Description=Spotify Hindsight memory (Docker)
After=docker.service network-online.target
Requires=docker.service

[Service]
Type=simple
Restart=on-failure
RestartSec=10
ExecStartPre=-/usr/bin/docker rm -f spotify-hindsight
ExecStart=/usr/local/bin/spotify-hindsight-run
ExecStop=/usr/bin/docker stop -t 30 spotify-hindsight
TimeoutStartSec=0

[Install]
WantedBy=multi-user.target
EOF

cat > /usr/local/bin/spotify-hindsight-run <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
set -a
. /etc/spotify-ai/app.env
set +a
: "${HINDSIGHT_API_LLM_API_KEY:?missing Hindsight LLM key}"
install -d -m 700 /var/lib/spotify-ai/hindsight
exec /usr/bin/docker run --name spotify-hindsight --rm --network host \
  -e PORT=8888 -e UI_PORT=9998 \
  -e HINDSIGHT_API_LLM_PROVIDER -e HINDSIGHT_API_LLM_MODEL \
  -e HINDSIGHT_API_LLM_BASE_URL -e HINDSIGHT_API_LLM_API_KEY \
  -v /var/lib/spotify-ai/hindsight:/home/hindsight/.pg0 \
  ghcr.io/vectorize-io/hindsight:latest
EOF
chmod 700 /usr/local/bin/spotify-hindsight-run

systemctl daemon-reload
systemctl enable spotify-hindsight spotify-ai spotify-memory \
  spotify-ai-ingest.timer spotify-ai-enrich.timer spotify-ai-snapshots.timer spotify-ai-taste.timer
systemctl restart spotify-hindsight
for i in $(seq 1 45); do
  curl --silent --fail --max-time 2 http://127.0.0.1:8888/health >/dev/null && break
  sleep 2
done
curl --silent --fail --max-time 5 http://127.0.0.1:8888/health >/dev/null
systemctl restart spotify-ai spotify-memory
systemctl start spotify-ai-ingest.timer spotify-ai-enrich.timer spotify-ai-snapshots.timer spotify-ai-taste.timer
echo "services + 4 timers installed"
