# AWS deployment runbook (Spotify AI)

Single t4g.small instance in `eu-north-1` — the app in Docker, a small LiteLLM
gateway beside it, nginx in front with a Let's Encrypt certificate and HTTP
basic auth, plus the hindsight and memory containers.

| Thing | Value |
| --- | --- |
| Instance | `i-0374d1820c39381ad` (`t4g.small`, Amazon Linux 2023) |
| Elastic IP | `13.61.87.11` (`eipalloc-0dc170ce7a5be6f59`) |
| Public URL | https://13-61-87-11.sslip.io (basic auth user `hoffe`) |
| SSH | `ssh -i ~/.ssh/id_ed25519 ec2-user@13.61.87.11` |
| Hindsight control plane | `https://hindsight-13-61-87-11.sslip.io` (same `hoffe` basic auth; nginx vhost `/etc/nginx/conf.d/hindsight.conf` → `127.0.0.1:9999`), cert `hindsight-13-61-87-11.sslip.io` |
| Code | `/opt/spotify-ai` (rsync'd, not a git checkout) |
| App unit | `spotify-ai.service` → `docker run --rm` of `spotify-ai:local` on `:8000` |
| App env | `/etc/spotify-ai/app.env` (0600 root) |
| LLM gateway | `spotify-litellm` container, `127.0.0.1:4000`, config `/opt/spotify-ai/deploy/aws/litellm/config.yaml` |
| Gateway env | `/etc/spotify-ai/litellm.env` (0600 root) |
| Secrets | SSM Parameter Store `/spotify-ai/opencode-go-key` (SecureString) |

### Hindsight sign-in

One login only: nginx basic auth `hoffe` (password held by the operator). The control plane's
own access-key gate stays **off** — `HINDSIGHT_CP_ACCESS_KEY` must remain unset in
`/etc/spotify-ai/app.env`, because the CP middleware skips its auth when that variable is
absent. Setting it re-enables the key prompt for every page and API call.


| Code | `/opt/spotify-ai` (rsync'd, not a git checkout) |
| App unit | `spotify-ai.service` → `docker run --rm` of `spotify-ai:local` on `:8000` |
| App env | `/etc/spotify-ai/app.env` (0600 root) |
| LLM gateway | `spotify-litellm` container, `127.0.0.1:4000`, config `/opt/spotify-ai/deploy/aws/litellm/config.yaml` |
| Gateway env | `/etc/spotify-ai/litellm.env` (0600 root) |
| Secrets | SSM Parameter Store `/spotify-ai/opencode-go-key` (SecureString) |



## Deploy the app

```bash
cd ~/repos/my-repo
./deploy/aws/deploy.sh            # rsync + docker build + restart + health wait
./deploy/aws/deploy.sh --skip-build   # config-only change
```

The script drops any container squatting on `:8000` before restarting: the unit
runs `docker run --rm`, so a crashed unit leaves randomly-named containers that
still hold the port and the "new" container silently fails to bind.

## LLM gateway

```bash
ssh ... 'sudo bash /opt/spotify-ai/deploy/aws/litellm/install-litellm.sh /opt/spotify-ai/deploy/aws/litellm'
ssh ... 'sudo bash /opt/spotify-ai/deploy/aws/configure-llm-env.sh'   # app -> gateway
ssh ... 'sudo systemctl restart spotify-ai'
```

`spotify-chat` = DeepSeek V4.1 Flash, `spotify-chat-cheap` = GLM 5.3 Flash (router
fallback), `spotify-chat-pro` = DeepSeek V4 Pro. All three proxy OpenCode Go; the
app additionally keeps a direct OpenCode Go fallback rail (`LLM_FALLBACK_*`) so a
gateway outage does not take the chat down.

Two further rail families are declared in the same config:

| Alias family | Serves | Credentials |
|---|---|---|
| `spotify-vertex`, `vertex-gemini-3.7-flash`, `vertex-gemini-3.8-flash` | Vertex AI directly (`vertex_ai/…`, location `global`) | service account JSON at `/etc/spotify-ai/google.json`, project from `GCP_VERTEXAI_PROJECT_ID` |
| `gemini-3.6-strict`, `gemini-3.7-strict`, `gemini-3.8-strict` | 9Router (`vx/gemini-*` behind an OpenAI-compatible endpoint) | `NINEROUTER_BASE_URL` + `NINEROUTER_API_KEY`, key in SSM `/spotify-ai/ninerouter-key` |

The **background rail** (`LLM_BACKGROUND_*`, which runs memory extraction) must
point at the local gateway on `spotify-chat-cheap`. Its settings default is
`http://127.0.0.1:8000/v1/chat/completions` — the app itself, which answers a
`302` to the HTML page, so extraction fails and nothing reaches memory.
`configure-llm-env.sh` pins it; a blank or `:8000` value there is a bug, not a
configuration choice.

Both are optional: a missing 9Router key logs a warning and the strict rails fall
back to Vertex, and Vertex failing falls back to `spotify-chat`, so the gateway
always answers.

### 9Router over a reverse tunnel

9Router is a Node server bound to **loopback on the operator's VPS**, so the AWS
gateway cannot dial it directly. `deploy/aws/9router-tunnel.service` runs on the
VPS and keeps an SSH reverse tunnel open — AWS `127.0.0.1:20130` → VPS
`127.0.0.1:20128`:

```bash
# on the VPS (the machine that runs 9Router)
sudo cp deploy/aws/9router-tunnel.service /etc/systemd/system/
sudo systemctl enable --now 9router-tunnel
systemctl is-enabled 9router-tunnel        # must survive a reboot
```

Port 20130 rather than 20128 on the AWS side, so the host never confuses the
tunnel with a 9Router it does not run. One-time prerequisites: an SSH keypair for
the tunnel user, its public half in `ec2-user`'s `authorized_keys`, and the app
host in the tunnel user's `known_hosts`.

### Verify every rail

```bash
ssh ... 'cd /opt/spotify-ai && sudo bash deploy/aws/verify_llm.sh'
```

This is the authoritative check — 17 assertions covering the settings endpoint,
every declared alias, one real completion per rail, and an app-side switch +
probe. The `served by` column is what matters: a strict alias answered by
`vertex-…` means 9Router was unreachable and the documented fallback ran. The
script deletes its test selection at the end so the deployment rail stays active.

Verify which rail served a turn:

```bash
ssh ... 'sudo docker logs spotify-litellm --since 5m | grep "POST /v1/chat/completions" | tail -3'
```

## Certificate / DNS

The hostname is IP-derived (`<ip-with-dashes>.sslip.io`), so it **changes if the
Elastic IP changes**. If that happens:

```bash
NEW=13-61-87-11.sslip.io
sudo certbot certonly --webroot -w /var/www/acme -d $NEW --non-interactive --agree-tos
sudo sed -i "s/server_name .*/server_name $NEW _;/" /etc/nginx/conf.d/spotify-ai.conf
sudo sed -i "s#/etc/letsencrypt/live/[^/]*/#/etc/letsencrypt/live/$NEW/#g" /etc/nginx/conf.d/spotify-ai.conf
sudo nginx -t && sudo systemctl reload nginx
```

## Troubleshooting

| Symptom | Check |
| --- | --- |
| 502 from nginx | `systemctl is-active spotify-ai`, `docker ps` (a stale container may hold `:8000`) |
| Chat streams only `: ping` frames | DB blocked (router waits), or the LLM rails are down: `docker logs spotify-litellm` |
| `uv sync --frozen` build failure | `uv.lock` must be in the build context; the Dockerfile needs `--no-install-project` (src-layout) |
| OOM / 137 exits | `free -m`, `swapon --show` — the 1 GB swapfile is created by the LiteLLM installer |
| Public URL TLS error | Elastic IP changed; re-issue the cert (above) |
