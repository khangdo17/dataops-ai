# Deployment guide ($0/month)

Nothing here has been provisioned. Limits were read from the providers' pages on 2026-12-24;
check them again when you create the resources.

| Service | Free-tier facts that matter | Source |
|---|---|---|
| Vercel Hobby | 100 GB transfer, 1M CDN requests; personal, non-commercial use | vercel.com/docs/plans/hobby |
| Render Free web service | 750 instance hours/month, sleeps after 15 min idle, about 1 min to wake, ephemeral disk, custom domain + TLS | render.com/docs/free |
| Neon Free | 100 CU-hours and 1 GB per project, suspends after 5 min idle | neon.com/pricing |

Do not add a keep-alive pinger, and leave the collection workflow's `schedule:` commented out.

## Fastest route: publish the demo only

The demo is static, so step 3 and the first DNS record are enough to put
`https://dataops.khangdo.dev/demo` online. Operator sign-in will not work until steps 1, 2 and 4.

## 1. Neon (database)

1. Create a free project (PostgreSQL 16, region near Singapore).
2. Copy the **direct** (not "pooled") connection string, including `sslmode=require`. A single
   backend process does not need the pooler, and migrations and advisory locks need a direct
   session. `postgresql://` is accepted as is.

pgvector is created by the migrations.

## 2. Render (backend)

1. New → Blueprint → this repository. It reads `render.yaml` (Docker, free plan, `/healthz`).
2. Enter the three prompted values: `DATABASE_URL` (from Neon), `BOOTSTRAP_ADMIN_EMAIL`,
   `BOOTSTRAP_ADMIN_PASSWORD` (long and unique). `JWT_SECRET` is generated.
3. Deploy. Migrations, registry seed and knowledge-base indexing run at container start.
4. Settings → Custom Domains: `api.dataops.khangdo.dev` (declared in the blueprint).

Auto-deploy is off: trigger deploys by hand after CI passes. Do not add `OPENAI_API_KEY`.

The bootstrap admin cannot execute recovery. Free instances have no shell, so create that account
from your machine against Neon:

```bash
cd backend && DATABASE_URL='<neon direct url>' uv run python -m dataops_ai.cli \
  create-operator --email you@example.com --role admin --recovery-execute
```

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
curl -s https://api.dataops.khangdo.dev/healthz          # 200
curl -s -o /dev/null -w '%{http_code}\n' https://api.dataops.khangdo.dev/docs   # 404
```

Then open `/demo`, sign in, run one simulation and delete it from the Simulation page. Sign-in works
only on the custom domains, not on `*.vercel.app` previews (the cookie is same-site, on purpose).
Check Neon compute usage after a few days.

## Rollback

Vercel and Render both redeploy a previous build from their dashboards. Migrations are
forward-only in production: take a Neon branch before deploying a new one.

## Environment variables

`render.yaml` holds the full production set and `.env.example` documents each name.
`APP_ENV=prod` refuses to start without `COOKIE_SECURE=true` and https-only CORS origins.
