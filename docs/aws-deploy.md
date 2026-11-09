# AWS deployment runbook (Spotify AI)

Single t4g.small instance in `eu-north-1` — the app in Docker, a small LiteLLM
gateway beside it, nginx in front with a Let's Encrypt certificate and HTTP
basic auth, plus the hindsight and memory containers.

| Thing | Value |
| --- | --- |
| Instance | `i-0374d1820c39381ad` (`t4g.small`, Amazon Linux 2023) |
| Elastic IP | `13.61.87.11` (`eipalloc-0dc170ce7a5be6f59`) |
| Public URL | https://13-61-87-11.sslip.io (basic auth user `dapperman`) |
| SSH | `ssh -i ~/.ssh/id_ed25519 ec2-user@13.61.87.11` |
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
