# Personal Secretary

Production-oriented FastAPI foundation for a privacy-bounded personal activity assistant. The backend ingests WhatsApp activity messages, Chrome extension tab metadata, manual activity logs, and supported Google history exports; stores sensitive raw payloads encrypted; normalizes events through deterministic rules; and rebuilds activity sessions idempotently through a durable PostgreSQL outbox plus Redis Streams workers.

## Architecture

- **API**: FastAPI app with versioned `/api/v1` routes, CORS allowlist, trusted-host checks, JSON structured logs, request-size limiting, `/healthz`, and `/readyz`.
- **Durable source of truth**: PostgreSQL 16 with Alembic migrations, SQLAlchemy 2 async ORM, `citext`, and `pgcrypto`.
- **Queue fan-out**: API writes domain rows and `queue_outbox` records in the same transaction. A dispatcher publishes to Redis Streams only after commit; worker handlers are idempotent and safe for at-least-once delivery.
- **Workers**: `python -m app.workers.cli serve` runs the outbox dispatcher and Redis Streams consumers for raw normalization, session rebuilds, WhatsApp outbox, and maintenance jobs.
- **Chrome extension**: Manifest V3 extension that is disabled by default and sends only active-tab metadata after backend URL/API key setup, exact backend-origin permission grant, and explicit enablement.
- **Evolution API**: Webhook endpoint receives WhatsApp messages from Evolution and outbound messages are sent only from the queued worker path.

## Privacy and retention behavior

The implementation preserves the non-invasive boundary from the plan:

- Collected: URL/title/domain/timing metadata, manual/WhatsApp text the user sends, and explicitly uploaded Google history export rows.
- Never collected: screenshots, keystrokes, clipboard data, DOM contents, form values, cookies, browser storage, page text extraction, desktop capture, or tab capture.
- Raw payloads, message bodies, URL/title fields, and import payloads are encrypted using AES-256-GCM envelopes with associated data.
- Credential-like URL parameters (`token`, `access_token`, `refresh_token`, `password`, `secret`, `api_key`, `code`, `session`, `jwt`, etc.) and URL fragments are redacted before storage/logging; non-credential parameters are retained for analytics.
- Default retention mode is `max_analytics`: encrypted raw data is retained until the user requests export/delete. Uploaded import files are discarded after parsing.

## Local deterministic tooling

This foundation intentionally uses lightweight deterministic local tools:

- `dateparser` resolves English relative dates such as `today`, `tomorrow`, `in 2 days`, and `next monday` in the user timezone.
- `rapidfuzz` supports local fuzzy matching where deterministic string similarity is useful.

Heavier ML/LLM packages and hosted LLM calls are deferred. Ambiguous or unsupported text is persisted as `classification_method='llm_pending'` for a future AI layer rather than adding heavyweight local inference in this foundation task.

## Requirements

- Python 3.12
- Node 20 for Chrome extension tests
- Docker Compose v2
- PostgreSQL 16 and Redis 7 for local integration/smoke flows

## Configuration

Copy and edit environment values:

```bash
cp .env.example .env
python - <<'PY'
import base64, os
print(base64.b64encode(os.urandom(32)).decode())
PY
```

Set the generated value as `FIELD_ENCRYPTION_KEY`. Important hardening settings:

- `REQUEST_MAX_BYTES`: global HTTP request body limit for advertised/streamed payloads.
- `IMPORT_UPLOAD_MAX_BYTES`, `IMPORT_MAX_ROWS`: Google import resource bounds.
- `INGESTION_RATE_LIMIT_ENABLED`, `INGESTION_RATE_LIMIT_PER_MINUTE`: browser/manual ingestion throttles.
- `WORKER_CONCURRENCY`, `WORKER_BATCH_SIZE`, `WORKER_POLL_INTERVAL_SECONDS`, `WORKER_PENDING_MIN_IDLE_MS`: worker fan-out and pending recovery controls.
- `QUEUE_MAX_JOB_ATTEMPTS`, `QUEUE_RETRY_BASE_SECONDS`: outbox retry/dead-letter behavior.
- `CORS_ORIGINS`, `TRUSTED_HOSTS`: deployment allowlists.
- `EVOLUTION_WEBHOOK_SECRET`: token/HMAC secret expected from Evolution webhooks.

## Development commands

```bash
make install          # backend editable install with dev tools
make lint             # ruff checks
make typecheck        # mypy app
make test             # backend pytest suite
make test-extension   # Vitest extension suite
make migrate          # alembic upgrade head
make run-api          # local uvicorn API
make run-worker       # local dispatcher + Redis Streams worker loop
make dispatch-once    # publish pending queue_outbox rows once
make worker-once      # recover/read/process Redis stream jobs once
make smoke-extension  # deterministic extension smoke checks + browser checklist
```

For services only:

```bash
make up       # postgres + redis
make down
```

For the full Docker stack:

```bash
make up-app   # postgres + redis + api + worker
make smoke    # run curl-based API smoke against http://localhost:8000
```

## API auth

- `POST /api/v1/auth/register`: first-user registration unless `ALLOW_ADMIN_BOOTSTRAP_REGISTRATION=true`.
- `POST /api/v1/auth/login`: returns a 15-minute JWT access token and opaque refresh token.
- `POST /api/v1/auth/refresh`: rotates refresh tokens.
- `POST /api/v1/auth/logout`: revokes refresh tokens.
- `POST /api/v1/auth/api-keys`: creates hashed API keys for `chrome_extension`, `google_history`, or `manual` clients.
- Browser ingestion uses `X-API-Key`; user endpoints use `Authorization: Bearer <access_token>`.

## Evolution setup

Configure your Evolution instance to call:

```text
POST https://<your-api-host>/api/v1/webhooks/evolution
```

Provide either `x-webhook-token: <EVOLUTION_WEBHOOK_SECRET>` or an HMAC SHA-256 signature header (`x-evolution-signature`, `x-signature`, or `x-hub-signature-256`) using the same secret. Inbound senders are mapped by `users.phone_e164` or active WhatsApp user sources. Outbound WhatsApp messages are persisted in `outbox_messages` and sent by workers through the Evolution client, not from request handlers.

## Chrome extension loading

1. Install/test dependencies:
   ```bash
   cd extensions/chrome-behavior-tracker
   npm ci --ignore-scripts
   npm test
   npm run smoke
   npm run smoke:browser
   ```
2. Open `chrome://extensions`, enable Developer mode, and **Load unpacked** from `extensions/chrome-behavior-tracker`.
3. Open the extension options page.
4. Enter backend URL (for example `http://localhost:8000`) and a `chrome_extension` API key created from `/api/v1/auth/api-keys`.
5. Click **Save and request backend permission** and approve only the exact backend origin.
6. Enable tracking. Visit sample pages and verify the backend receives only sanitized metadata.
7. Pause/resume and disable tracking to verify no events are sent while inactive.

Browser-based extension automation is implemented in `scripts/extension-browser-smoke.mjs` and runs through `npm run smoke:browser` or `make smoke-extension-browser`. It starts a local mock ingestion API, loads the unpacked MV3 extension in Chromium, configures the real options page, enables tracking, visits sample pages, asserts sanitized metadata arrives, and checks pause/disable/forbidden URL behavior. Set `CHROMIUM_PATH` if Chromium is not available at the default `/snap/bin/chromium`.

## Google import formats

`POST /api/v1/imports/google-history` accepts multipart `file=` uploads for:

- Google Takeout My Activity JSON with `time`, `title`, optional `titleUrl`, `header`, `products`.
- Chrome BrowserHistory JSON entries with `time_usec`, `url`, `title`.
- YouTube watch-history JSON entries with `time`, `title`, `titleUrl`.
- Normalized CSV rows with `time`, `title`, `url`, optional `header`, `products`.

Unsupported schemas return HTTP 422. Duplicate uploads use deterministic external IDs and do not duplicate raw events.

## Deployment hardening

- Run with `APP_ENV=production`, strong `JWT_SECRET`, and a base64 32-byte `FIELD_ENCRYPTION_KEY`.
- Restrict `CORS_ORIGINS` and `TRUSTED_HOSTS` to real frontend/API hostnames.
- Keep PostgreSQL and Redis on private networks. The Compose stack uses named volumes (`postgres-data`, `redis-data`) and Redis AOF (`--appendonly yes --appendfsync everysec`).
- Enable HTTPS/TLS and secure cookies at the reverse proxy/application edge.
- Monitor `/healthz` for process liveness and `/readyz` for PostgreSQL/Redis readiness.
- Keep worker concurrency conservative until Redis/PostgreSQL capacity is measured; then increase `WORKER_CONCURRENCY` and `WORKER_BATCH_SIZE`.
- Logs are structured JSON and include safe identifiers/status/error classes, not tokens, decrypted payloads, raw bodies, full URLs, query strings, or raw IP addresses.

Example log shape:

```json
{"level":"INFO","message":"worker_tick","worker":"dispatcher","processed":3}
{"level":"WARNING","message":"queue_outbox_publish_failed","stream_name":"raw-events","error_class":"ConnectionError"}
```

## Smoke validation

API smoke script:

```bash
make up-app
./scripts/backend-smoke.sh
```

The script checks health/readiness, register/login, API-key creation, explicit goal creation/listing, browser event ingestion, manual event ingestion, Evolution webhook acceptance, Google import, and event/session listing. By default it drains local workers with `make dispatch-once`/`make worker-once` and asserts normalized events and sessions exist. Set `RUN_LOCAL_WORKER_ONCE=0` only when you want API-only smoke without worker normalization/session assertions.

Extension smoke:

```bash
node scripts/extension-smoke-check.mjs
```

Automated browser smoke:

```bash
cd extensions/chrome-behavior-tracker
npm run smoke:browser
```

This command installs/provisions Playwright Chromium when needed, uses `CHROMIUM_PATH` if provided, configures the options UI against a local mock API, verifies sanitized events arrive, and asserts pause/disable/forbidden URL flows do not send events.

## Final validation checklist

```bash
make lint
make typecheck
make test
cd extensions/chrome-behavior-tracker && npm ci --ignore-scripts && npm test && npm run smoke && npm run smoke:browser
make up-app
make smoke
make down
```

If Docker or browser UI automation is unavailable in the current environment, run the deterministic unit/smoke scripts above and complete the documented browser checklist on a workstation with Chromium.

## Troubleshooting

- `FIELD_ENCRYPTION_KEY` errors: ensure it is base64 for exactly 32 bytes.
- `readyz` reports PostgreSQL/Redis unavailable: start `make up` or verify `DATABASE_URL`/`REDIS_URL`.
- Registration returns 403: first user already exists; login or set `ALLOW_ADMIN_BOOTSTRAP_REGISTRATION=true` for local smoke only.
- Extension sends nothing: verify backend URL, exact-origin permission grant, API key, tracking enabled, and not paused.
- Import returns 422: confirm the file matches one of the explicit supported schemas and does not exceed configured size/row limits.
- Worker appears idle: inspect `queue_outbox` pending rows, Redis stream groups, and worker logs for retry error classes.
