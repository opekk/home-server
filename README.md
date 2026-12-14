# Home Server

Self-hosted infrastructure running on a ThinkPad T430 with Debian 13. All services run in Docker containers, exposed to the internet through a Cloudflare Tunnel and proxied by Caddy.

## Architecture

```
Internet → Cloudflare Tunnel → Caddy (reverse proxy)
                                  ├── portfolio.opekk.dev   → Astro static site
                                  ├── sensors.opekk.dev     → Temperature dashboard
                                  ├── exams.opekk.dev       → Static quiz page
                                  └── webhook.opekk.dev     → Deploy webhook
```

## Services

| Service | Image / Build | Description |
|---------|---------------|-------------|
| **Caddy** | `caddy:2.11-alpine` | Reverse proxy with security headers, routes traffic to all services |
| **Cloudflared** | `cloudflare/cloudflared:2026.3.0` | Cloudflare Tunnel — exposes services to the internet without opening ports |
| **Portfolio** | Built from [opekk/portfolio](https://github.com/opekk/portfolio) | Static portfolio site built with Astro |
| **Sensors** | Built from [opekk/temperature-sensor](https://github.com/opekk/temperature-sensor) | Reads temperature data from an ESP32 over serial and serves a dashboard |
| **Exams** | Served by Caddy | Publishes only the root `index.html` from `opekk/exams` |
| **Webhook** | Built from `deploy/` | Receives GitHub push events, pulls changes, and rebuilds services with zero downtime |

## CI/CD

A push to `main` on a configured repo triggers automatic deployment:

1. GitHub sends a webhook with HMAC-SHA256 signature
2. `webhook-listener.py` verifies the signature and matches the repo to a service via `repos.json`
3. For container services, `deploy.sh` pulls the latest code, builds a new image, and swaps the container while Caddy retries during the brief gap
4. For exams, the listener downloads the latest `main` page and atomically replaces `projects/exams/index.html`. Caddy picks it up immediately.

### Enable exams deployments

1. Create a fine-grained GitHub token limited to `opekk/exams` with read-only **Contents** access. Set `EXAMS_GITHUB_TOKEN` in the server's untracked `.env`.
2. With the updated home-server files on the server, run `docker compose up -d --build webhook` once.
3. In `opekk/exams` under **Settings → Webhooks**, configure `https://webhook.opekk.dev/` for push events with `application/json`. Use the server's existing `WEBHOOK_SECRET` as the webhook secret.
4. Push the finished `index.html` to `main`. Check `docker compose logs --tail=50 webhook` for `Published opekk/exams`. The webhook acknowledges the push before the download finishes.

The listener leaves the current page in place if the download fails. It never uploads source PDFs or builds `preview.html`. Exams pushes with `docs:` or `chore:` also deploy. Include `[skip deploy]` or `[skip ci]` to skip a push.

## File Structure

```
home-server/
├── docker-compose.yml       # All service definitions
├── Caddyfile                # Reverse proxy routes
├── .env                     # Secrets (not committed)
├── projects/                # Cloned project repos (git-ignored)
│   ├── exams/               # Published index.html
│   ├── portfolio/           # github.com/opekk/portfolio
│   └── temperature-sensor/  # github.com/opekk/temperature-sensor
└── deploy/
    ├── webhook-listener.py  # GitHub webhook receiver
    ├── deploy.sh            # Clone/pull + rebuild script
    ├── repos.json           # Repo → service mapping
    ├── Dockerfile           # Webhook container image
    ├── cleanup.sh           # Docker image pruning
    └── update-images.sh     # Pull latest base images
```
