# Free Pooja backend

FastAPI service for the personalised sankalp MVP. "Design" section numbers below refer to
the internal design doc, `docs/backend_system_design.md`, which is kept out of the
repository (it is in `.gitignore`); ask the maintainer for a copy.

The website sends four tapped choices (gender, नगर/ग्राम, intention, family yes/no), the
user's voice clip for each stop and funnel events. Name, parent, gotra, city and family
are never typed: the user says them aloud, and the clips are the record. This
service stores them in **Supabase Postgres** (and the clips in object storage). On
completion it puts an `assemble` job in the Postgres queue **in the same transaction**, so
a confirmed order can never exist without its job.

Audio assembly, the WhatsApp webhook and the muhurat scheduler are **not built yet**. A
future worker claims `assemble` jobs (`FOR UPDATE SKIP LOCKED`, design 5.2) and reads the
order and its `order_recordings` to build the MP3 with ffmpeg.

## Quick start

```bash
cp .env.example .env          # set DATABASE_URL to your Supabase connection string
uv sync
uv run alembic upgrade head   # create the tables
make dev                      # http://localhost:8000/docs
```

## API (v1)

| Method | Path | What |
| :--- | :--- | :--- |
| `GET` | `/api/v1/config` | Public settings for the site (WhatsApp number, UPI payee, dakshina amounts, Turnstile site key) |
| `POST` | `/api/v1/orders` | The tap-only form (`gender`, `place_form`, `intention`, `has_family`) → draft order. Returns `access_token`. Send a random `Idempotency-Key` header so a retry returns the same order (with a fresh token) |
| `GET` | `/api/v1/orders/{id}` | Status, required / uploaded / missing slots |
| `POST` | `/api/v1/orders/{id}/start` | Sankalp started (`mode`: `voice` or `read_along`). Idempotent, also used to resume: omit `mode` to keep the first one; a different mode is a `409` |
| `PUT` | `/api/v1/orders/{id}/recordings/{slot}` | Multipart voice clip for a stop (`repeat_1..3`, `city`, `gotra`, `parent`, `name`, `family`). Re-uploading replaces it |
| `POST` | `/api/v1/orders/{id}/complete` | All required slots uploaded → `confirmed` + `assemble` job. Idempotent |
| `POST` | `/api/v1/orders/{id}/dakshina` | Chip tapped / "बाद में" / "दक्षिणा दे दी" (honour system) |
| `POST` | `/api/v1/events` | Funnel events (design 0.10). Each event needs a random `id` (keep it on retry) so a retried batch is stored once; `at` needs a timezone offset. Events without an order are capped per IP and hour |
| `GET` | `/healthz`, `/readyz` | Liveness, readiness (checks the DB) |

Order calls need the `X-Order-Token` header. A wrong token gets the same `404` as a missing
order, so order ids can't be probed. Errors always have this shape:
`{"error": {"code", "message", "details", "request_id"}}`.

## Architecture

```
src/free_pooja/
  domain/          pure business code: entities + state machine (models.py), enums, errors,
                   ports.py (the Protocols every adapter implements)
  services/        use cases: OrderService, RecordingService, EventService
  repositories/    sqlalchemy/ (Postgres adapters + UnitOfWork), memory/ (fakes for tests)
  storage/         R2Storage, SupabaseStorage, LocalFileStorage, InMemoryStorage
  integrations/    Cloudflare Turnstile (or a no-op verifier)
  db/              tables + engine (persistence only)
  api/             FastAPI routes, schemas, deps, error mapping, middleware
  container.py     composition root: the only place that picks the adapter for each port
  main.py          create_app() factory
migrations/        Alembic (source of truth for the live schema)
```

**Dependency injection.** Services take their collaborators (`UnitOfWorkFactory`,
`ObjectStorage`, `CaptchaVerifier`, `Clock`, `Hasher`) in their constructors and only
know the Protocols in `domain/ports.py`. `container.py` wires the concrete adapters, and
routes receive services through `Annotated[..., Depends(...)]` providers in `api/deps.py`.
Tests build the same app with in-memory adapters (`tests/conftest.py`) and need no
database.

**Common changes:**

* *Another object store.* Add an adapter with `put`/`delete` in `storage/adapters.py`
  and select it in `container.build_storage` (`R2Storage` works with any S3 endpoint).
* *Swap the queue for SQS.* Implement `JobQueue` and wire it in `container.py`. Note that
  you then lose the same-transaction guarantee, so use an outbox.
* *Add the WhatsApp webhook.* Add a new service (phone limits, code → order) and a route
  module. The domain `Order` already has `wa_message_at`, `muhurat_at` and `phone_hash`.
* *Add the assembly worker.* A separate entrypoint (`python -m free_pooja.worker`) that
  builds the same `Container` and claims `assemble` jobs.
* *Change the schema.* Edit `db/tables.py`, then
  `make migration m="..."` → review → `make migrate`.

## Supabase setup

1. **Database URL.** Go to Project Settings → Database → Connection string → URI. Use the
   *Session pooler* (port 5432) or the direct connection, and change the scheme to
   `postgresql+psycopg://`. Prepared statements are turned off, so the transaction pooler
   (6543) works too.
2. **Run** `uv run alembic upgrade head`. Every table gets **row-level security with no
   policies**, so Supabase's public REST API (anon key) can't read or write them. The API
   connects as the owner and isn't affected.
3. **Voice clips.** To store them in Cloudflare R2 instead, see *Cloudflare R2* below.
   To store them in Supabase Storage, create a **private** bucket
   `recordings`, then set `STORAGE_BACKEND=supabase`, `SUPABASE_URL` and
   `SUPABASE_SERVICE_ROLE_KEY` (server-side only, never in the website).

## Cloudflare R2

R2 charges nothing for bandwidth (egress), only for storage over 10 GB a month and per
request, so it suits both the voice clips and the Pandit videos. Use two buckets:

1. **Enable R2** in the Cloudflare dashboard (R2 → Overview). It asks for a payment
   method even on the free tier.
2. **Clips: a private bucket**, e.g. `npx wrangler r2 bucket create pooja-recordings`.
   Leave public access off. Under R2 → Manage API tokens, create a token with *Object
   Read & Write* on that bucket only, and set `STORAGE_BACKEND=r2`, `R2_ACCOUNT_ID`,
   `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY` and `R2_BUCKET`.
3. **Pandit videos: a public bucket**, e.g. `pooja-media`, connected to a custom domain
   (bucket → Settings → Custom Domains, e.g. `media.example.com`). Don't use the
   `r2.dev` URL in production: it is rate-limited and isn't cached. Upload with
   `scripts/upload_media.sh pooja-media ../free-pooja-web/public/media/v1 v1` and set
   `MEDIA_BASE_URL=https://media.example.com/v1` (the version folder is part of the
   base). `GET /api/v1/config` returns it, and the site plays
   `{media_base_url}/clips/<id>.mp4`. Files are cached for a year and marked immutable;
   to change a video, upload the set under a new prefix (`v2`) and point the base at it.

R2 serves the MP4s as plain files with range requests, so they play progressively in the
browser. For adaptive bitrate streaming (HLS/DASH) you'd need Cloudflare Stream, a
separate paid product.

## Changing the UPI payee without a redeploy

`GET /api/v1/config` takes the UPI payee from the one row of the `site_settings` table,
falling back to `.env` (`UPI_PAYEE_ADDRESS`, `UPI_PAYEE_NAME`, `UPI_QR_PAYLOAD`) for any
column that is NULL. Edit the row in Supabase's Table Editor or SQL editor; the site picks
it up within 30 seconds (`SITE_SETTINGS_CACHE_SECONDS`), with no restart.

```sql
-- Personal UPI ID, amount filled in by the site. A UPI ID other than the .env one never
-- uses the .env QR; '' turns off the .env QR for the .env UPI ID too.
UPDATE site_settings SET upi_payee_address = 'yourname@okaxis';
-- Back to the .env values.
UPDATE site_settings SET upi_payee_address = NULL, upi_payee_name = NULL, upi_qr_payload = NULL;
```

The table refuses a value that isn't a UPI ID (`name@bank`), an empty name, or a QR
link that doesn't start with `upi://pay?`. If the database can't be read, the API keeps
the last payee it read.

## Deploying

Production runs on the Hostinger VPS (CloudPanel) at `https://api.freepooja.me`: CloudPanel's
nginx handles SSL and proxies to the container on `127.0.0.1:8100` (`compose.yaml`, in
`/opt/free-pooja-backend` on the server with its `.env`).

**To deploy**, push to `main` with `[deploy]` in the last commit message:

```bash
git commit --allow-empty -m "Deploy [deploy]" && git push
```

or run the workflow by hand (`gh workflow run ci-cd.yml --ref main`). `.github/workflows/ci-cd.yml`
runs the checks, pushes the image to GHCR tagged with the commit, then over SSH (as `deploy`)
pulls it, runs `alembic upgrade head`, restarts and checks `/readyz` through the public URL.
Other pushes and pull requests only run the checks and build the image. The `production`
environment on GitHub holds `VPS_HOST`, `VPS_USER`, `VPS_PORT`, `VPS_SSH_KEY`,
`VPS_KNOWN_HOSTS` (secrets) and `API_URL` (variable). To roll back, on the server:
`API_IMAGE=ghcr.io/bhaveshupadhyay/free-pooja-backend:<sha> docker compose up -d`.

* `ENVIRONMENT=production` refuses to start unless `HASH_SALT` is a random secret (32+
  characters), `CORS_ORIGINS` lists the website's public origin, `STORAGE_BACKEND` is
  `r2` or `supabase` (a container's own disk is lost when it is replaced), and
  `MEDIA_BASE_URL`, if set, is https on a custom domain.
* **Client IP.** Rate limits are keyed on the client IP. Uvicorn runs with
  `--no-proxy-headers`, so a caller can't pick its address with `X-Forwarded-For`. Behind
  a proxy or CDN, set `CLIENT_IP_HEADER` (e.g. `cf-connecting-ip`) and `TRUSTED_PROXIES`
  to the proxy's addresses/CIDRs; the header is read only on connections from those
  addresses, and the proxy must overwrite it. Don't expose port 8000 to other networks.
* **Body size.** Bodies over `MAX_UPLOAD_BYTES` + 64 KB are refused before parsing. Set
  the same cap in the reverse proxy (e.g. nginx `client_max_body_size 3m`) so oversized
  uploads are dropped at the edge.

## Development

```bash
make check                     # ruff + mypy (strict) + tests
TEST_DATABASE_URL=postgresql+psycopg://postgres:postgres@localhost:5432/pooja_test make test-integration
docker build -t free-pooja-api .
```

The integration test **drops and re-creates the schema**. Point it only at a throwaway
database.

## Where the user's voice goes

Each stop's clip is uploaded as soon as the user finishes speaking, and stored at
`orders/{order_id}/raw/{slot}-{upload_id}.webm|.m4a` in object storage (a new key per
upload, so a re-recording never overwrites the clip a committed row points to). That's
the private R2 or Supabase bucket in production, and `./.data/storage` locally. The `order_recordings` table has
one row per slot (`city`, `gotra`, `parent`, `name`, `family`, `repeat_1..3`) with its
`storage_key`, MIME type and duration.

Every upload's key is written to the `storage_cleanup` table *before* its bytes are
stored, and publishing the recording removes it in the same transaction that points the
row at it. A replaced clip's key is added in that transaction too and deleted right after.
So any object that might exist without a recording row is always listed there: a storage
timeout, a failed or ambiguous commit, or a failed delete leaves its key queued. Run the
sweep on a schedule (e.g. every 15 minutes from cron or a scheduled container):

```bash
make sweep-storage             # python -m free_pooja.cleanup
```

It deletes queued keys older than an hour that no recording references, and exits
non-zero if a delete failed (those stay queued). A worker gets an order's clips with:

```sql
SELECT slot, storage_key, mime FROM order_recordings WHERE order_id = $1;
```

The `name`, `gotra`, ... text columns on `orders` stay empty for now. They are there for
Phase 2: transcribe the clips (speech-to-text), then render the names in the Pandit's voice.

## Privacy

Names, gotra, city and voice clips are personal data. They are never logged: logs carry
order ids and request ids only. Validation errors don't echo the submitted values. IPs are
stored only as keyed HMAC hashes (`HASH_SALT`). Still to do before launch: column
encryption for PII and the 7-day deletion of clips after delivery (design 0.9).
