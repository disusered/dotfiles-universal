# Langfuse

Rotz-managed self-hosted Langfuse 4.78.0: the tracing UI and API for the Brain
agent and Brain Portal. Six rootless Podman containers share one network: web,
worker, PostgreSQL 17, ClickHouse 26.3, Redis 7 and MinIO. Only the web
container publishes a port, on `127.0.0.1:43150`; Caddy routes
`https://langfuse.disusered.com` on the personal tailnet. DNS is owned by Cat
Infra and applied through its CI.

## Install

`/data/langfuse` must exist and belong to you. Create it once:

```sh
sudo install -d -o "$USER" -g "$USER" /data/langfuse
```

Then:

```sh
~/.rotz/bin/rotz install /tools/langfuse
~/.rotz/bin/rotz install /tools/caddy
```

The installer writes private configuration only when none exists, links the
Quadlets, pulls the pinned images, starts the stack and enables a daily backup
timer. Existing secrets are preserved on reinstall. The first user's email
comes from `LANGFUSE_INIT_USER_EMAIL`, or from Git's global `user.email`.

Nothing private is in Git:

- `~/.config/langfuse/langfuse.env`: web and worker settings and secrets.
- `~/.config/langfuse/init.env`: the organization, project, first user and
  the project's API keys, created on first start if they do not exist.
- `~/.config/langfuse/{postgres,clickhouse,minio}.env`, `redis.conf`: store
  credentials.
- `/data/langfuse/{postgres,clickhouse,clickhouse-logs,redis,minio}`: data.
  Images live in Podman's store under `/home`; data does not.
- `/data/langfuse/backups`: PostgreSQL dumps.

Sign-up is disabled, usage telemetry to Langfuse is off, and batch export is
off. MinIO is not published, so direct media upload from a browser or SDK does
not work; the tracing clients here send no media.

## Connect the tracing clients

The Brain agent and Portal read the project keys through
`utilities/langfuse/provision-credentials.mjs` in Herding Cats, which encrypts
them with `systemd-creds --user` and writes `70-langfuse.conf` drop-ins for
`brain-portal.service`, `brain-portal-worker.service`, `brain-portal-mcp.service`,
and `brain-agent.service`. Copy `LANGFUSE_INIT_PROJECT_PUBLIC_KEY` and
`LANGFUSE_INIT_PROJECT_SECRET_KEY` from `init.env` into the 1Password item
`Personal/Langfuse Self-Hosted`, then follow `utilities/langfuse/README.md`
there. Sign in to the UI with the email and password in `init.env`.

Traces propagate W3C `traceparent` across Portal routes, signed `portal-mcp`
calls, `brain-agent` pet threads, delegated `/v1/runs` workers, and Decision
0117 Session Document publishes (`surface:*`, `cat:<id>`,
`workload:<chat|delegated|subagent|dream>`). Pass `--host https://langfuse.disusered.com`
whenever querying observations with `npx langfuse-cli`.

## Operations

```sh
systemctl --user status langfuse.service langfuse-worker.service langfuse-postgres.service langfuse-clickhouse.service langfuse-redis.service langfuse-minio.service
curl --fail http://127.0.0.1:43150/api/public/health
systemctl --user start langfuse-backup.service
du -sh /data/langfuse/*
```

Starting `langfuse.service` starts the four stores and, once web reports
healthy after its migrations, the worker. Stopping it stops only the web
container; `cfg dev off` stops all six. The weekly Podman prune removes only
dangling images, so the pinned images survive a pause.

The daily 04:40 backup dumps PostgreSQL (users, project, keys, dashboards)
without stopping anything and keeps the newest 14 dumps. Traces in ClickHouse
and raw events in MinIO are not backed up. Dumps contain hashed API keys and
encrypted secrets; treat them as private.

ClickHouse keeps its own system log tables, which grow without a limit set
here. If `/data/langfuse/clickhouse` grows faster than the traces explain, add
a retention setting for those tables.

## Upgrade

Edit the image pins in the Quadlets and `dot.yaml` together, read the Langfuse
release notes for the versions in between, then re-run the module. Web applies
database migrations on start. `postgres:17` and `redis:7-alpine` are major-tag
pins; `Pull=missing` keeps the local copy until it is pulled again.

## Move to another host

Stop all six services, copy `/data/langfuse` and `~/.config/langfuse` with
ownership preserved (run the copy inside `podman unshare`, because PostgreSQL
and ClickHouse files belong to container users), install this module on the
new host, and point the `langfuse` DNS record in Cat Infra at it. The hostname
and API keys stay the same, so the tracing clients need no change.
