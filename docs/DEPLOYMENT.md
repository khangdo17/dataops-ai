# Deployment guide ($0/month)

The resources exist; see the status below. Limits were read from the providers' pages on
2026-12-24; check them again before relying on them.

## Current status (2026-12-24)

| Part | State | How it is known |
|---|---|---|
| Frontend | `https://dataops.khangdo.dev`, Vercel, `main` at `c8f2824` (PR #9) | Vercel status on the commit; smoke test below |
| Backend | `https://api.dataops.khangdo.dev`, Render Free, deployed from `3679ab9` | GitHub deployment record; `/healthz` 200 |
| Database | Neon Free, Singapore, PostgreSQL 18 | Reported by the owner; not checked directly |

Backend code and `render.yaml` are identical between `3679ab9` and `c8f2824`, so the backend needs
no redeploy. Render auto-deploy is off.

Verified on 2026-12-24: `/healthz` returns ok; `/readyz` without a token returns 403; the CORS
preflight allows `https://dataops.khangdo.dev`; the public demo's six walkthroughs resolve in light
and dark at 1440 and 390px; the demo made no request outside its own origin.

**Not verified:** `/readyz` with the token, operator sign-in and a simulation in production, the
client-address check in section 5, the environment values actually set on Render, and Neon usage.
The values in section 2 are what `render.yaml` declares. The sections below are the original setup
steps, kept for rebuilding.

| Service | Free-tier facts that matter | Source |
|---|---|---|
| Vercel Hobby | 100 GB transfer, 1M CDN requests; personal, non-commercial use | vercel.com/docs/plans/hobby |
| Render Free web service | 750 instance hours/month, sleeps after 15 min idle, about 1 min to wake, ephemeral disk, custom domain + TLS | render.com/docs/free |
| Neon Free | 100 CU-hours and 1 GB per project, suspends after 5 min idle | neon.com/pricing |

Do not add a keep-alive pinger, and leave the collection workflow's `schedule:` commented out.

## Fastest route: publish the demo only

The demo is static, so step 3 and the first DNS record are enough to put
`https://dataops.khangdo.dev/demo` online. Operator sign-in will not work until steps 1, 2 and 4.

## Order

Neon → Render → verify the backend → DNS for the API → operator account → check sign-in.
The frontend and its DNS record are already live if the demo is published.

## 1. Neon (database)

- PostgreSQL 18 (tested locally on 18.7) or 16, a region near the backend.
- Use the **direct** connection string (host **without** `-pooler`), keeping `?sslmode=require`
  (and `channel_binding=require` if shown). Migrations and advisory locks need a direct session.
  `postgresql://` is accepted as is.
- The role must be allowed to `CREATE EXTENSION vector` in the database. Neon's default database
  owner is; migrations create it. The schema must be empty or already migrated by this project.

## 2. Render (backend)

New → Blueprint → this repository (`render.yaml`: Docker, **free** plan, context `.`,
`backend/Dockerfile`, health check `/healthz`). Render asks for three values:

| Variable | Value |
|---|---|
| `DATABASE_URL` | the Neon direct connection string |
| `BOOTSTRAP_ADMIN_EMAIL` | the first admin's email |
| `BOOTSTRAP_ADMIN_PASSWORD` | long and unique, at least 12 characters |

The blueprint sets or generates the rest; check them in the Environment tab:

```
APP_ENV=prod
COOKIE_SECURE=true
CORS_ALLOWED_ORIGINS=https://dataops.khangdo.dev
CLIENT_IP_HEADER=cf-connecting-ip
JWT_SECRET=<generated>
READINESS_TOKEN=<generated>
SCHEDULER_MODE=off
COLLECTION_ENABLED=false
CONNECTOR_MODE=fixture
ALLOW_UPSTREAM_ACCESS=false
INTELLIGENCE_ENABLED=true
LLM_PROVIDER=offline
LLM_LIVE_ENABLED=false
KB_INDEX_ON_START=true
```

Do not add `OPENAI_API_KEY` or `DATABASE_URL_DIRECT`. `PORT` is provided by Render. Optional
limits: `RATE_LIMIT_PER_MINUTE` (240) and `AUTH_RATE_LIMIT_PER_MINUTE` (20), per client.

Start-up runs migrations, admin bootstrap, registry seed and knowledge indexing before serving. At
a local 0.1 CPU / 512 MB limit that took 112 s on an empty database and 56 s after a restart, with
a sampled peak of 133 MiB (database on the same machine, so Neon latency adds to it). Expect the
first request after sleep to take Render's wake-up time plus this.

Logins run two at a time (each password check uses 64 MiB); the rest get `429`. In a local flood
of 120 concurrent logins from distinct addresses the container stayed under 110 MiB with no
errors, but `/healthz` took up to 9 s. A sustained distributed flood could therefore fail Render's
health check and block sign-in; in-app limits cannot prevent that.

After the first successful start you may delete `BOOTSTRAP_ADMIN_PASSWORD`.

Then add the custom domain `api.dataops.khangdo.dev` and the DNS record (section 4). Auto-deploy is
off: deploy by hand after CI passes.

The bootstrap admin cannot execute recovery. Free instances have no shell, so create that account
from your machine against Neon (it prompts for a password):

```bash
cd backend && DATABASE_URL='<neon direct url>' uv run python -m dataops_ai.cli \
  create-operator --email you+recovery@example.com --role admin --recovery-execute
```

Use a different address from the bootstrap admin: existing accounts are not changed.

## 3. Vercel (frontend)

1. Import the repository, **Root Directory** `frontend`, framework Next.js, default commands.
2. Environment variable (Production): `NEXT_PUBLIC_API_BASE_URL=https://api.dataops.khangdo.dev`.
   It is baked in at build time, so redeploy if it changes.
3. Settings → Domains: add `dataops.khangdo.dev`.

## 4. DNS for `khangdo.dev`

| Type | Name | Value |
|---|---|---|
| CNAME | `dataops` | the target Vercel shows for the domain |
| CNAME | `api.dataops` | the `<service>.onrender.com` hostname Render shows |

Add no record on the apex, so the portfolio site is untouched. `.dev` requires HTTPS; both providers
issue certificates once DNS resolves. If your DNS host proxies traffic, set these records to DNS-only
until the certificates are issued.

## 5. Verify

```bash
API=https://api.dataops.khangdo.dev
curl -s $API/healthz                                        # {"status":"ok"}
curl -s -o /dev/null -w '%{http_code}\n' $API/readyz        # 403, database not touched
curl -s -H "X-Readiness-Token: <token from Render>" $API/readyz   # ready
curl -s -o /dev/null -w '%{http_code}\n' $API/docs          # 404
# Client address check: send a forged header with a wrong password
curl -s -X POST $API/api/v1/auth/login -H 'Content-Type: application/json' \
  -H 'CF-Connecting-IP: 192.0.2.1' -d '{"email":"probe@example.com","password":"not-the-password"}'
```

In Render's logs, `login failed client=...` must show **your** public address, not `192.0.2.1`
(Cloudflare may instead reject the forged request, which is also fine; then repeat without the
header). If it shows a private or edge address, lockout and rate limits are shared by everyone:
stop and report it. This could not be tested before deploying and is not yet recorded as done.

Then sign in at `/login`, run one simulation and delete it. Sign-in works only on the custom
domains, not on `*.vercel.app`. Check Neon compute usage after a few days.

## Rollback

Vercel and Render both redeploy a previous build from their dashboards. Migrations are
forward-only in production: take a Neon branch before deploying a new one.

## Environment variables

`render.yaml` holds the full production set and `.env.example` documents each name.
`APP_ENV=prod` refuses to start without `COOKIE_SECURE=true` and https-only CORS origins.
