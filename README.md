# pix-django-lab

An idempotent Pix payment API with a transactional outbox — built as an
interview-grade lab on a Django/DRF + React/TypeScript + Azure stack.

The whole design in one sentence: **the client generates one
`Idempotency-Key` per payment intention, the database unique constraint is
the final arbiter of duplicates, money is `Decimal` end to end, and every
committed payment writes its outbox event in the same transaction.**

> **Article series.** A 7-part technical write-up of this lab lives on
> [narditech.com](https://narditech.com/articles/#pix-django-lab). Start with
> [Part 1: Pix, exactly once](https://narditech.com/articles/pix-django-lab-1-pix-exactly-once/).
> [Part 7](https://narditech.com/articles/pix-django-lab-7-oracle-cloud-what-changed/)
> covers what changed on Oracle Cloud.

![stack](https://img.shields.io/badge/Django_5.2-DRF-092E20) ![stack](https://img.shields.io/badge/React-TypeScript-3178C6) ![stack](https://img.shields.io/badge/PostgreSQL_local-Azure_SQL_prod-336791) ![stack](https://img.shields.io/badge/outbox-Service_Bus-0078D4)

## Quickstart (Docker, Windows PowerShell)

Prerequisite: Docker Desktop running.

```powershell
cd pix-django-lab
docker compose up --build
```

Then open:

| URL | What |
|---|---|
| http://localhost:5173 | React front-end — Bank / Alice / Bob / Log screens |
| http://localhost:8000/api/health/ | API health |
| http://localhost:8000/api/accounts/ | Accounts JSON |

Services: `db` (PostgreSQL 16, host port 5433 to avoid clashing with a local
install), `api` (Django + gunicorn, migrates and seeds Alice 100.00 / Bob
0.00 on boot), `front` (React build served by nginx). Data survives restarts
in the `pgdata` volume; `docker compose down -v` wipes it.

Optional background outbox publisher (console/fake transport by default —
watch it log published events):

```powershell
docker compose --profile publisher up --build
```

## The 60-second demo

1. **Bank** screen: Alice 100.00, Bob 0.00, total 100.00.
2. **Alice** screen: point at the visible Idempotency-Key — "the key is born
   in the browser (`crypto.randomUUID()`), once per intention, not per
   attempt." Send 12.34 → **COMMITTED**, Alice 87.66, total still 100.00.
3. Press **Send again — same key** → **IDEMPOTENT-REPLAYED: true**, same
   `payment_id`, balances unchanged. Two POSTs, one movement.
4. Change the amount to 99.99 but keep the key → **422**: the key was already
   spent on a different payload. **New payment intention** mints a fresh key.
5. **Log / Outbox**: the committed payment's event sits *pending*; **Publish
   pending events now** drains it (or start the `publisher` profile and watch
   it drain on its own).

## Architecture

```mermaid
flowchart LR
    subgraph Client
        UI["React + TS<br/>Bank / Alice / Bob / Log<br/>crypto.randomUUID() per intention"]
    end
    subgraph API["Django + DRF (gunicorn)"]
        VIEW["POST /api/pix/payments/<br/>Idempotency-Key header"]
        SVC["Payment service<br/>atomic debit/credit<br/>select_for_update, Decimal"]
    end
    subgraph DB["PostgreSQL local · Azure SQL in prod"]
        ACC[("accounts")]
        PAY[("payments<br/>UNIQUE idempotency_key")]
        OUT[("outbox_events")]
    end
    PUB["Publisher<br/>manage.py publish_outbox<br/>claim lease + SKIP LOCKED"]
    SB["Azure Service Bus<br/>queue pix-payment-events<br/>duplicate detection"]
    FAKE["Console / in-memory<br/>transport (demo + tests)"]

    UI -->|"amount as string '12.34'"| VIEW --> SVC
    SVC -->|"one transaction"| ACC & PAY & OUT
    PUB -->|"drain pending"| OUT
    PUB -->|"OUTBOX_TRANSPORT=azure_service_bus"| SB
    PUB -->|"default"| FAKE
```

```mermaid
sequenceDiagram
    participant B as Browser
    participant A as API
    participant D as Database
    participant P as Publisher
    participant S as Service Bus

    B->>B: key = crypto.randomUUID() (once per intention)
    B->>A: POST /pix/payments/ Idempotency-Key: key, amount "12.34"
    A->>D: BEGIN · lock accounts (slug order) · re-check key
    A->>D: debit + credit + INSERT payment + INSERT outbox event
    A->>D: COMMIT
    A-->>B: 201 COMMITTED, Idempotent-Replayed: false
    B->>A: retry (timeout / double-click), same key + payload
    A->>D: key exists, fingerprint matches
    A-->>B: 200 same payment_id, Idempotent-Replayed: true
    P->>D: claim pending outbox rows (lease)
    P->>S: publish (message_id = event id)
    P->>D: mark published
```

## API

`POST /api/pix/payments/` — header `Idempotency-Key: <uuid>` (required):

```json
{ "payer": "alice", "payee": "bob", "amount": "12.34", "description": "Pix demo" }
```

| Case | Result |
|---|---|
| First commit | `201`, `Idempotent-Replayed: false` |
| Same key + same payload (retry) | `200`, same `payment_id`, `Idempotent-Replayed: true`, no money moves |
| Same key + different payload | `422` `idempotency_key_conflict` |
| Insufficient funds | `422` `insufficient_funds` (key **not** spent; corrected retry works) |
| Missing / non-UUID key, bad amount, self-payment | `400` |
| Amount as JSON number (`12.34` unquoted) | `400` — money travels as a string, never float |
| Unknown account | `404` `account_not_found` |

Errors share one shape: `{"error": {"code": "...", "message": "..."}}`.

Other endpoints: `GET /api/accounts/`, `GET /api/accounts/<slug>/`,
`GET /api/pix/payments/list/`, `GET /api/outbox/`, `GET /api/health/`, plus
demo-only `POST /api/demo/reset/` and `POST /api/outbox/drain/` (disabled by
`DEMO_ENDPOINTS_ENABLED=0`, which the Bicep template sets).

Try it by hand (PowerShell):

```powershell
$key = [guid]::NewGuid().ToString()
$headers = @{ "Idempotency-Key" = $key }
$body = '{"payer":"alice","payee":"bob","amount":"12.34","description":"curl demo"}'
Invoke-RestMethod -Method Post -Uri http://localhost:8000/api/pix/payments/ -Headers $headers -Body $body -ContentType 'application/json'
# Run the same command again: replayed=true, same payment_id.
```

## Design decisions

**Idempotency key per intention, generated by the client.** Only the client
knows where one intention ends and the next begins (a server-generated key
cannot distinguish a retry from a second, identical payment). The front-end
keeps the key in component state, shows it on screen, and only mints a new
one on "New payment intention".

**The unique constraint is the arbiter, not application checks.** A
check-then-insert race is exactly how double debits happen. The service
layers defenses: fast-path replay lookup → account rows locked with
`select_for_update` in deterministic slug order (opposite transfers queue
instead of deadlocking) → key re-checked inside the lock → `UNIQUE
(idempotency_key)` catches whatever still races, and the resulting
`IntegrityError` (caught *outside* the atomic block) is converted into a
replay or a 422. Never a 500, never a double debit. An 8-thread test fires
the same intention concurrently and asserts exactly one commit.

**Fingerprint distinguishes retry from key reuse.** A SHA-256 of the
canonical payload (amount normalized, so `"12.3"` = `"12.30"`) is stored with
the payment. Same key + same fingerprint = replay; same key + different
fingerprint = 422, because silently accepting either payload would be wrong.

**Decimal money, string on the wire.** `DecimalField(14,2)` in the DB,
`Decimal` in Python, `"12.34"` in JSON, integer cents when the front-end
sums. A JSON number amount is rejected with 400: `12.34` has no exact float
representation, and importing that error into a ledger is unrecoverable.
Amounts with more than two decimal places are rejected, never rounded.

**Transactional outbox, at-least-once delivery.** The event row is written in
the same transaction as the debit/credit — no dual-write window where money
moved but no event exists (or vice versa). The publisher leases a batch
(`claimed_at`, `SELECT ... FOR UPDATE SKIP LOCKED` where supported),
publishes *outside* any DB transaction, then marks rows published. A crash
between publish and mark republishes; consumers deduplicate on the event id
(also the Service Bus `message_id`, with broker duplicate detection on).
Mark-then-publish could *lose* events, which is the one outcome payments
must not have.

**Publisher abstraction, env-switched transport.** `OUTBOX_TRANSPORT=console`
(fake/local, the demo default) or `memory` (tests) or `azure_service_bus`
(real SDK code path, lazy import, `AZURE_SERVICEBUS_CONNECTION_STRING` from
the environment / Key Vault). Same drain code in all three.

**PostgreSQL locally, Azure SQL (SQL Server) in production.** Models use only
portable features, so only the settings change: `DATABASE_URL` selects
PostgreSQL, `SQL_HOST` (which the Bicep template sets) selects Azure SQL
through `mssql-django`, and the password comes from Key Vault. With neither,
`manage.py` uses a SQLite file for local runs, but the container refuses to
start: payments in a file inside a container disappear with it.

## Compensation & reconciliation (the part demos skip)

A committed payment is **never edited or deleted**. If money must go back —
a Pix *devolução*, a mistaken transfer, a downstream failure after commit —
the correction is a **new compensating payment** in the opposite direction,
with its own idempotency key and a reference to the original, so the ledger
tells the whole story and every step is itself retry-safe. (A `reverses`
self-FK on `Payment` is the first schema addition for that.)

Reconciliation is the safety net that proves the books match reality:
scheduled jobs compare the internal ledger against external statements (in
real Pix: SPI/PSP settlement files and DICT-resolved account data), park
breaks in a suspense account instead of forcing balances, and alert on
aging unreconciled items and on outbox events stuck pending. Idempotency
prevents duplicates *we* create; reconciliation catches everything else —
including the other side's bugs. This lab has neither external statements
nor a suspense account; the outbox `attempts`/`last_error` columns and the
Log screen are the visible seam where that monitoring attaches.

## Mapping to Azure production

| Lab | Production (see `infra/main.bicep`) |
|---|---|
| `api` container (gunicorn) | Container Apps `*-api`, 1–3 replicas, external ingress |
| `publisher` compose profile | Container Apps `*-publisher`, same image, no ingress |
| PostgreSQL 16 | Azure SQL (S0) via `mssql-django`; same models/constraints |
| Console transport | Service Bus queue, duplicate detection, DLQ |
| `.env` values | Key Vault secrets + managed identity (AcrPull, Secrets User, Data Sender) |
| nginx front | Static Web Apps / Front Door + CDN (not in the template) |
| Demo reset/drain endpoints | `DEMO_ENDPOINTS_ENABLED=0` |

## Validated on Azure

On December 25, 2026, this lab was deployed to a real Azure subscription with
`infra/main.bicep`, at commit `c3f815d`:

- All 33 tests passed against Azure SQL.
- A payment sent twice through the public API moved money once. Of eight
  copies sent at the same time, one was committed and seven were replays.
- Two payments left two events in the outbox and two messages in Service Bus.
- After the API container was restarted, the balances were still there.

It was deleted the same day. This is a proof of concept, and keeping it online
would cost money without proving anything new. Load, a Service Bus outage,
several publisher replicas, private networking and the front-end were not
tested there. The logs, the screenshots and what went wrong are in
[docs/azure-validation-2026-12-25](docs/azure-validation-2026-12-25/README.md).

## Validated on Oracle Cloud

On December 27, 2026, the same lab passed the same checks on a real Oracle Cloud
account, with `infra/oci/main.tf` (Terraform):

| Lab | Oracle Cloud (see [infra/oci](infra/oci/README.md)) |
|---|---|
| `api` and `publisher` containers | Container Instances, private, behind an API Gateway |
| PostgreSQL 16 | Autonomous Transaction Processing (Always Free) via Django's own Oracle backend |
| Console transport | Queue, FIFO type, with the event id as deduplication id |

- The test suite passed against Autonomous Database (37 passed, 2 skipped because
  they need files that are not in the image).
- A payment sent twice moved money once. Of eight copies sent at the same time,
  one was committed and seven were replays.
- An event sent to the queue a second time was not stored again.

It was deleted the same day too. The logs, the screenshots, the two changes that
Oracle needed and what was not tested are in
[docs/oci-validation-2026-12-27](docs/oci-validation-2026-12-27/README.md).

## Tests

```powershell
docker compose run --rm api python -m pytest -q   # against PostgreSQL
```

Or without Docker (SQLite fallback, same suite):

```powershell
cd backend
py -m venv .venv; .venv\Scripts\Activate.ps1
pip install -r requirements.txt
python -m pytest -q
```

39 tests: happy path + outbox atomicity, idempotent retry/replay, same key
different payload → 422, amount normalization, missing/invalid key,
insufficient funds (nothing written, key not spent), invalid amounts
(zero/negative/3dp/garbage/comma/NaN/Infinity/oversized), float amount rejection, self-payment,
unknown account, exact-balance edge, **8-thread concurrent duplicates →
exactly one commit**, concurrent distinct intentions, publisher drain,
two publishers in parallel taking disjoint batches,
failed publish stays pending with attempts recorded, transport selection,
the Azure and OCI transports requiring their settings, the Bicep and Terraform
templates and the settings agreeing on the database, and the container refusing
to start without one or waiting for another one to migrate. Locally verified on SQLite
(file-backed test DB so threads share it); on PostgreSQL the row locks
serialize the same race earlier — the invariant is identical either way.

## Run without Docker

```powershell
# Terminal 1 -- API on SQLite
cd backend
py -m venv .venv; .venv\Scripts\Activate.ps1
pip install -r requirements.txt
python manage.py migrate
python manage.py seed_demo
python manage.py runserver 8000
# Terminal 2 -- publisher (optional)
python manage.py publish_outbox
# Terminal 3 -- front-end (Vite dev server)
cd ..\frontend
npm install
npm run dev        # http://localhost:5173
```

## Honest limits

- **No auth.** Anyone can pay as Alice. Production: OAuth2/OIDC + per-account
  authorization, and the idempotency key scoped per client/account.
- **Not real Pix.** No DICT key resolution, no SPI settlement, no QR/BR Code,
  no end-to-end ID (`e2eid`), no PSP limits or fraud checks. This is the
  idempotency/ledger/outbox core those integrations would sit on.
- **Balance column, not a double-entry ledger.** Production appends balanced
  ledger entries and derives/caches balances; the mutable column here keeps
  the demo legible while transfers stay atomic and locked.
- **Single currency (BRL), two fixed demo accounts**, synchronous commit —
  real Pix has pending/settled states and asynchronous confirmation, which
  is where a payment state machine (and compensation, above) earns its keep.
- **Idempotency keys never expire here.** Production typically retains them
  24h–7d, then archives; the fingerprint check must live as long as retries
  are plausible.
- **Not online.** The Azure and Oracle Cloud validations above were one run each,
  on one day each. CI tests against PostgreSQL, SQLite and Oracle Database, and
  not against SQL Server. Networking/auth hardening is listed in
  `infra/README.md`.

## Layout

```
pix-django-lab/
├── docker-compose.yml          # db + api + front (+ publisher profile)
├── backend/
│   ├── config/                 # settings (env-driven), urls, wsgi
│   ├── payments/
│   │   ├── models.py           # Account, Payment (UNIQUE key), OutboxEvent
│   │   ├── services.py         # the one place money moves
│   │   ├── publishers.py       # console / memory / Azure Service Bus / OCI Queue
│   │   ├── outbox.py           # claim-lease drain, at-least-once
│   │   ├── views.py            # DRF API, one error shape
│   │   ├── management/commands/# publish_outbox, seed_demo
│   │   └── tests/              # 39 pytest-django tests
│   ├── entrypoint.py           # migrate + seed + gunicorn/publisher
│   └── Dockerfile
├── frontend/                   # React + TypeScript (Vite), nginx in compose
│   └── src/App.tsx             # Bank / Alice / Bob / Log, key per intention
├── docs/                       # logs and screenshots of the two cloud validations
└── infra/
    ├── main.bicep              # Container Apps, Azure SQL, Service Bus, Key Vault
    ├── oci/                    # the same lab on Oracle Cloud (Terraform)
    └── README.md
```

---

[Nardi Tech](https://narditech.com) · [github.com/narditech](https://github.com/narditech)
