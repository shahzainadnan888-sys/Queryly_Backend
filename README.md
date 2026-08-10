# Queryly — Backend

AI-powered search platform API — a conversational assistant that decides for
itself when a question needs the live web or a real place on a map, and answers
from what it finds.

The backend is complete: platform foundation, data layer, authentication, user
management, AI chat, web search, maps and nearby-business search, favourites,
a per-user dashboard, administration, and the performance layer underneath all
of it — caching, rate limiting, request de-duplication, background maintenance
and runtime metrics.

## Stack

| Concern        | Choice                                   |
| -------------- | ---------------------------------------- |
| Runtime        | Python 3.13, uvicorn                     |
| Framework      | FastAPI, Pydantic v2, pydantic-settings  |
| Database       | PostgreSQL (Neon) via SQLAlchemy 2.0 async + asyncpg |
| Migrations     | Alembic (async)                          |
| Cache          | Redis (Upstash) via `redis.asyncio`      |
| HTTP client    | httpx                                    |
| Logging        | Loguru                                   |
| Auth           | JWT (PyJWT) + Argon2id (argon2-cffi)     |
| AI             | Groq (official SDK), SSE streaming       |
| Web search     | Tavily over httpx, Redis-cached          |
| Email          | Mailjet (`mailjet-rest`, off the event loop), Jinja2 templates |
| Observability  | In-process metrics, Redis-backed rate limiting |
| Tooling        | ruff (lint + format), mypy, pytest, pre-commit, Docker |
| Maps           | OpenStreetMap — Nominatim + Overpass, Redis-cached |

## Getting started

```bash
uv sync                                   # install dependencies
cp .env.example .env                      # then fill in the real values
uv run alembic upgrade head               # create the schema
uv run uvicorn app.main:app --reload      # http://localhost:8000
```

Or run the whole stack — API, PostgreSQL and Redis — in containers:

```bash
docker compose up --build
```

Useful entrypoints:

| Path                    | Purpose                                    |
| ----------------------- | ------------------------------------------ |
| `/`                     | Service identity                           |
| `/api/v1/auth/*`        | Registration, sign-in, tokens, passwords   |
| `/api/v1/users/*`       | Profiles, account settings, admin search   |
| `/api/v1/chat/*`        | AI chat, streaming, conversation history   |
| `/api/v1/search/*`      | AI web search, streaming, search history   |
| `/api/v1/location/*`    | Geocoding, nearby businesses, location history |
| `/api/v1/favorites/*`   | Saved places, searches and conversations   |
| `/api/v1/dashboard`     | The signed-in user's activity summary      |
| `/api/v1/admin/*`       | Account moderation and platform statistics |
| `/api/v1/system/*`      | Metrics, cache state, deep health, maintenance |
| `/media/*`              | Locally stored uploads (profile pictures)  |
| `/docs`                 | Swagger UI (disabled in production)        |
| `/redoc`                | ReDoc (disabled in production)             |
| `/api/v1`               | API version root                           |
| `/api/v1/health`        | Aggregate health: app + database + Redis   |
| `/api/v1/health/live`   | Liveness probe (no dependencies touched)   |
| `/api/v1/health/ready`  | Readiness probe (fails on any degradation) |
| `/api/v1/version`       | Version and runtime metadata               |

## Project layout

```
app/
  api/v1/routes/     HTTP routes, thin — delegate to services
  common/            shared types, enums and protocols
  core/              config, logging, database, redis, middleware, exceptions,
                     dependencies, security, password, tokens, storage, constants
  models/            SQLAlchemy declarative base and mixins
  repositories/      data access (repository pattern)
  schemas/           pydantic request/response contracts
  services/          business logic (service pattern)
  utils/             stateless helpers
  main.py            application factory + lifespan
db/migrations/       Alembic environment and revisions
scripts/             operational scripts
tests/               pytest suite
```

Dependencies flow in one direction: `api → services → repositories → models`,
with `core`, `schemas`, `common` and `utils` available to every layer.

## Authentication

Email/password accounts with JWT bearer tokens. No OAuth or social sign-in.

| Endpoint | Auth | Purpose |
| -------- | ---- | ------- |
| `POST /api/v1/auth/register` | — | Create an account, returns a token pair |
| `POST /api/v1/auth/login` | — | Sign in with email **or** username |
| `POST /api/v1/auth/refresh` | — | Rotate a refresh token into a new pair |
| `POST /api/v1/auth/logout` | Bearer | Revoke the access token (and refresh token, if sent) |
| `POST /api/v1/auth/forgot-password` | — | Issue a single-use reset token and mail the link |
| `POST /api/v1/auth/reset-password` | — | Complete a reset |
| `POST /api/v1/auth/change-password` | Bearer | Replace the password after re-authenticating |
| `GET /api/v1/auth/me` | Bearer | The current account |

```bash
curl -X POST localhost:8000/api/v1/auth/register -H 'Content-Type: application/json' \
  -d '{"email":"you@example.com","username":"you","password":"Str0ng!Passw0rd"}'

curl localhost:8000/api/v1/auth/me -H "Authorization: Bearer <access token>"
```

### Passwords

Argon2id (OWASP's second recommended configuration) via `app.core.password`.
A password must be at least 8 characters and contain an uppercase letter, a
lowercase letter, a number and a special character; a small deny-list of common
passwords is refused outright. Every failing rule is reported at once in
`meta.error.details`. Digests hashed with outdated parameters are transparently
upgraded on the next successful sign-in.

### Tokens

Three signed types — `access`, `refresh` and `reset` — each carrying `sub`,
`jti`, `iat`, `nbf`, `exp`, `iss`, `aud` and `type`. The type is verified on
every decode, so a refresh token can never be replayed as an access token, and
the issuer/audience checks reject tokens minted for another service.

Revocation state lives in Redis and stores only token identifiers, with a TTL
matching each token's remaining life:

- **Sign-out** revokes the access token and, when supplied, the refresh token.
- **Refresh rotates**: the presented refresh token is revoked as the new pair is
  issued, so a stolen token stops working once the legitimate holder refreshes.
- **Reset tokens are single-use**, burnt by an atomic compare-and-delete, and
  issuing a new one supersedes any outstanding token for that account.

Cache-outage policy: refresh and reset checks **fail closed** (a token that
cannot be verified as live is refused); access-token checks **fail open**, so a
Redis outage degrades sign-out rather than locking every caller out of the API.

### Protecting a route

```python
from app.core.dependencies import ActiveUserDep, CurrentUserDep, OptionalUserDep, SuperuserDep

async def handler(user: ActiveUserDep): ...      # authenticated + active
async def admin(user: SuperuserDep): ...         # active + superuser
async def public(user: OptionalUserDep): ...     # personalised when signed in
```

### Security properties

- **No user enumeration**: wrong password and unknown account return the same
  401 body, and the password is verified against a dummy hash when no account
  matches so both paths cost the same time. `forgot-password` always answers
  identically.
- **Key strength**: HS256 requires a 32-byte key (RFC 7518 §3.2); the settings
  refuse to start in production with a shorter one.
- **Nothing leaks**: digests never leave the repository layer, `Authorization`
  headers are redacted in logs, and passwords are carried as `SecretStr`.

**Registration mails a six-digit code.** Confirming it at
`POST /api/v1/auth/verify-email/confirm` sets `is_verified` and sends the welcome
message, once. Verification is **not a gate**: the token pair returned by
`/auth/register` works immediately and sign-in is never blocked on an
unconfirmed address — the flag records that the address behind an account is one
its owner can read, and nothing more. The code is never in an API response, in
any environment. Outside production the password-reset **link token** is
returned in the response body so that flow can be completed without reading a
mailbox; it is withheld in production.

Rate limiting is enabled by default (see
[Performance, caching and traffic management](#performance-caching-and-traffic-management)).

Not implemented: account lockout after repeated failed sign-ins. One-time codes
*are* capped — five wrong guesses destroy the code — but a password may still be
guessed at until the request limiter intervenes.

## User management

Profile and account endpoints, all of them authenticated.

| Endpoint | Auth | Purpose |
| -------- | ---- | ------- |
| `GET /api/v1/users/me` | Bearer | My full profile |
| `PATCH /api/v1/users/me` | Bearer | Partial profile update |
| `DELETE /api/v1/users/me` | Bearer | Close my account (soft delete) |
| `GET /api/v1/users/me/account` | Bearer | Account status and preferences |
| `POST /api/v1/users/me/deactivate` | Bearer | Suspend my account |
| `POST /api/v1/users/me/profile-picture` | Bearer | Upload a profile picture |
| `DELETE /api/v1/users/me/profile-picture` | Bearer | Remove it |
| `GET /api/v1/users/{user_id}` | Bearer | Another user's **public** profile |
| `GET /api/v1/users` | Superuser | Search accounts |
| `GET /api/v1/users/statistics` | Superuser | Counts by account state |
| `POST /api/v1/users/{user_id}/reactivate` | Superuser | Reopen an account |

Editable fields: `username`, `email`, `first_name`, `last_name`, `bio`,
`country` (ISO 3166-1 alpha-2), `city`, `timezone` (validated against the IANA
database), `language` (BCP 47), and the profile picture. A `PATCH` writes only
the keys present in the body — omitting a field leaves it alone, sending `null`
clears it. The handle and the address must both be unused.

The repository filters every update against an explicit editable-field set, so
`is_superuser`, `is_active` and `hashed_password` are unreachable from a profile
request no matter how the payload is shaped.

### Read shapes

`PublicUserResponse` (what others see) carries only handle, display name, bio,
picture and coarse location — no email, no flags, no identifiers. Closed and
deactivated accounts return `404` rather than `403`, so the endpoint cannot
confirm an identifier was ever in use. `UserResponse` is the owner's/admin's
view; `UserInternal` adds the digest and is never returned.

### Profile pictures

JPG, JPEG, PNG and WEBP up to 5 MB. The format is read from the file's magic
bytes, so a renamed `.png` or a spoofed `Content-Type` is rejected; the stored
extension comes from the detected type. Uploads stream in 64 KB chunks and are
refused as soon as the limit is passed. Replacing a picture deletes the old file.

Storage sits behind the `FileStorage` protocol in `app.core.storage`, and the
database holds an opaque **key** (`avatars/<uuid>.png`), never a URL. Moving to
S3 or Cloudinary means writing one class and changing `get_storage()` — no
service, repository, route or stored value changes. The local backend is served
from `/media`, generates keys server-side, and refuses keys that escape the
media root.

### Closing vs deactivating

Both are reversible and neither deletes a row:

| | `is_active` | `deleted_at` | Reopened by |
| - | - | - | - |
| Deactivate | `false` | unset | An administrator |
| Close (`DELETE /me`) | `false` | stamped | An administrator |

Closing requires the current password and `confirm: true`, so a stolen access
token alone cannot destroy an account, and the caller's token is revoked
immediately. Sign-in is refused for both states.

## Email

[Mailjet](https://www.mailjet.com) is the transport. Its SDK (`mailjet-rest`) is
synchronous — `requests` underneath — so each send is handed to a worker thread
rather than blocking the event loop for an HTTPS round trip. A Resend transport
is kept alongside it behind the same contract; **the provider is chosen by what
is configured**, Mailjet when it has a key pair, and there is no fallback from
one to the other.

| Piece | Where | Job |
| ----- | ----- | --- |
| `EmailService` | `app/services/email_service.py` | One method per message: render, record, send |
| `EmailRenderer` | `app/services/email_renderer.py` | Template → HTML **and** plain text |
| `email_transport` | `app/services/email_transport.py` | What a transport is, and which one is in use |
| `MailjetClient` | `app/services/mailjet_client.py` | The transport, its retries and refusals |
| `email_dispatcher` | `app/services/email_dispatcher.py` | Queue a send to run after the response |
| `VerificationService` | `app/services/verification_service.py` | Issues and spends the codes that confirm an address |
| `ReengagementService` | `app/services/reengagement_service.py` | The three campaigns and their guards |
| `DeviceService` | `app/services/device_service.py` | Which devices an account has signed in from |

Fourteen message types, each with a template under `app/templates/email/`:
verification code, welcome, password reset, login alert, three booking messages,
property enquiry, three support messages, and the three re-engagement campaigns.

**Sending never raises.** Every message is a side effect of something the user
has already done — the account exists, the booking is made. Losing that because
a mail server was briefly unreachable would be the wrong trade, so a failure is
recorded on the delivery log and swallowed.

**Everything is queued.** Messages go out on `BackgroundTasks`, so no caller
waits on the provider and a Mailjet outage is not a Queryly outage. Because a
background task runs *after* the request-scoped session is closed, a queued
message opens a session of its own — a task holding the request's service would
write its log through a dead connection. A caller may name the record a message
is about, and dispatch is then **idempotent** on it: raising a ticket mails its
author and the support inbox exactly once each, however often the request is
retried.

**A 200 is not a delivery.** Mailjet's v3.1 API answers `200 OK` with a
per-message status in the body, so a message refused for a bad address or an
unvalidated sender arrives as HTTP success. The body is what decides, or the log
would claim a message reached somebody it never reached.

**A 4xx is never retried.** A rejected address or an unvalidated sender is
rejected identically however often it is presented. Only timeouts, connection
errors, `408`, `429` and `5xx` are retried, up to `EMAIL_MAX_ATTEMPTS`.

Every attempt is written to `email_logs` *before* the provider is called, so a
send that dies mid-flight leaves a record, along with which provider carried it.
The message body is never stored — that would put every password-reset link and
every verification code in the database in the clear. `skipped` (sending
switched off) is kept out of the delivery rate, since configuration is not an
outage. Read it at `GET /api/v1/admin/emails`.

### One-time codes

Six digits, ten minutes, five wrong guesses. Only the SHA-256 digest is stored
and comparison is constant-time; reaching the attempt cap destroys the code
rather than merely refusing the attempt. Two rate limits sit deliberately in two
places: a 60-second resend cooldown in Redis, and an hourly cap counted in the
database so it survives a cache flush — the limit that protects somebody's inbox
must not be clearable by restarting Redis.

### Re-engagement

Three campaigns (`come_back`, `miss_you`, `weekly_digest`), run from
`POST /api/v1/admin/emails/campaigns/{campaign}/run` or a scheduler. Three
guards apply before anything is sent: the account wants email, nothing of the
kind has gone out for a fortnight, and one run is capped so a misconfigured
scheduler cannot mail the whole user base in a loop. Note that being **verified**
is deliberately *not* among them — the campaigns will mail an unconfirmed
address, which is worth knowing because repeatedly mailing addresses that bounce
is how a sending domain earns a reputation problem.

"Session end" is modelled as *absence* rather than a tab-close event — a browser
cannot reliably report one — so `last_active_at` is stamped as the user works and
a nudge is considered once they have been gone long enough.

### Login alerts

Only an unrecognised device raises one; an alert on every sign-in trains people
to ignore it. The fingerprint digests the browser, the OS and the *network* —
narrowed to the `/24` or `/48` — because a phone changing cell tower is not a new
device. Devices are remembered for 90 days. When Redis is unavailable the
sign-in is treated as familiar, since an outage is not evidence about the device.

### Configuration

`MAILJET_API_KEY` and `MAILJET_SECRET_KEY` select Mailjet; both halves are
required, since the API authenticates with the pair. `MAILJET_FROM_EMAIL` must
be an address **validated in the Mailjet account** — Mailjet refuses to send
from anything else, and the client names that failure rather than passing the
provider's bare message through. `SUPPORT_EMAIL` is both the address printed in
every footer and the inbox new tickets are announced to.
`EMAIL_ENABLED=false` renders and logs messages without calling the provider,
which is what a local environment wants. Full variable list in
[API.md](API.md#configuration) and `.env.example`.

## AI chat

Conversational AI backed by Groq, with the full exchange persisted.

| Endpoint | Purpose |
| -------- | ------- |
| `POST /api/v1/chat` | Send a message, wait for the complete reply |
| `POST /api/v1/chat/stream` | Same, streamed token by token as SSE |
| `GET /api/v1/chat/conversations` | List my conversations (paginated, searchable) |
| `GET /api/v1/chat/conversations/{id}` | One conversation with a page of its transcript |
| `PATCH /api/v1/chat/conversations/{id}` | Rename |
| `DELETE /api/v1/chat/conversations/{id}` | Delete one |
| `DELETE /api/v1/chat/conversations` | Delete all |
| `GET /api/v1/chat/conversations/statistics` | My conversation, message and token counts |

Every endpoint requires a bearer token, and every conversation lookup is scoped
to its owner — another account's thread reports `404`, never `403`.

```bash
curl -X POST localhost:8000/api/v1/chat -H "Authorization: Bearer <token>" \
  -H 'Content-Type: application/json' -d '{"message":"What is a database index?"}'

curl -N -X POST localhost:8000/api/v1/chat/stream -H "Authorization: Bearer <token>" \
  -H 'Content-Type: application/json' -d '{"message":"Count to five."}'
```

Omit `conversation_id` to start a thread — its title is derived from the first
message — or pass one to continue. `model`, `temperature` and `max_tokens` may
be overridden per request; otherwise the configured defaults apply.

### Streaming

`POST /chat/stream` returns `text/event-stream`. Each line is `data: <json>`
carrying an `event` field: `start` (conversation id, title, model), `delta`
(a `content` fragment to append), `done` (stored message id and token usage) or
`error`. The stream closes with `data: [DONE]`.

This is the one endpoint that does not use the standard envelope — it is not
JSON. Two consequences shape its design:

- **A mid-stream failure cannot change the status code**, which is already
  `200`, so it arrives as a final `error` event instead. Whatever text was
  produced before the failure is still persisted.
- **The request-scoped session is closed before the body is sent**, so the
  generator opens its own via an injected session factory. That factory is a
  dependency, which is what lets the streaming tests run inside a rolled-back
  transaction.

Delta payloads preserve whitespace exactly; the base schema's whitespace
stripping is disabled for them and for stored message content, since a fragment
is often just the space between two words.

### Token accounting

The provider's reported usage is always preferred and stored per exchange;
when a stream ends without a usage report the count is estimated from the text
and flagged `estimated: true`. Each conversation carries running
`prompt_tokens`, `completion_tokens` and `total_tokens` alongside the model
that produced its latest reply.

### System prompts

The system prompt is composed from independent sections (`app/services/prompts.py`).
Each reads a `PromptContext` and either contributes text or declines. Adding a
capability is one class plus one registration:

```python
builder.register_section(WebSearchSection())   # renders only when results exist
```

`PromptContext` already declares `location`, `search_results`, `places` and
`businesses`, so the next milestone fills a field and writes a section without
touching the builder, `ChatService`, or any route.

### Failure handling

Provider failures map onto the standard error vocabulary: timeout → `504`
`ai_timeout`, rate limit → `429` `ai_rate_limited` (with `Retry-After` when the
provider sends one), rejection or unreachable host → `502` `ai_provider_error`,
missing API key → `503` `ai_unavailable`. A failed turn keeps the user's
message and invents no reply.

## AI web search

The assistant decides for itself whether a question needs the live web, and
only then searches.

| Endpoint | Purpose |
| -------- | ------- |
| `POST /api/v1/search` | Ask; searched only if needed |
| `POST /api/v1/search/stream` | Same, streamed, with decision and sources first |
| `GET /api/v1/search/history` | My recorded searches (paginated, searchable) |
| `GET /api/v1/search/history/statistics` | Totals, cache hits, top queries |
| `DELETE /api/v1/search/history` | Clear my history |

```bash
curl -X POST localhost:8000/api/v1/search -H "Authorization: Bearer <token>" \
  -H 'Content-Type: application/json' -d '{"message":"Current Bitcoin price"}'
```

### The pipeline

```
message → decide → cache → provider → rank → grounded answer → history
             ↓ no
          answer directly
```

**Deciding** runs in two stages. Rules settle the obvious cases with no model
call at all — `Hi`, `My name is John` and `Translate this` are answered
directly; `latest`, `today's` and `current price` go straight to search. Only
genuinely ambiguous messages reach a small classifier model, which returns a
strict JSON verdict with a category and a refined query. If the classifier
fails, the turn is answered directly rather than blocked.

**Ranking** blends three signals — the provider's relevance (0.6), freshness
(0.2) and domain authority (0.2) — after dropping duplicate URLs and restated
titles. Freshness decays on a per-topic half-life: a day-old article is stale
news but a perfectly current programming reference.

**Caching** is keyed on a digest of the normalised query, category and result
count, with a shorter TTL for news, sports and finance. A Redis lock collapses
*concurrent* identical searches so ten simultaneous askers cost one upstream
call. Every cache operation fails open.

**Grounding** happens through the prompt sections added in the chat milestone:
`WebSearchSection` renders only when results are present, instructs the model to
write in its own words, cite inline as `[1]`, and close with a `Sources:` list.
Raw provider output is never returned as the answer.

### Categories

`web`, `news`, `technology`, `programming`, `company`, `product`, `medical`,
`education`, `travel`, `finance`, `sports`, `science`. The category picks the
provider's topic and crawl depth, the freshness half-life and the cache TTL.

### Integration with chat

A searched turn is persisted exactly like a chat turn — same conversations,
messages and token accounting — so `/chat/conversations` lists both. Pass
`conversation_id` to continue an existing thread from either endpoint.

### Failure handling

A search failure degrades the turn instead of failing it: the assistant answers
from what it knows, `decision.needs_search` still reports that a search was
wanted, and the history records `result_count: 0`. Provider errors map to
`504 search_timeout`, `429 search_rate_limited`, `502 search_provider_error`
and `503 search_unavailable` when a search is requested directly.

Only searches that actually reached a provider are recorded in the history —
messages answered without the web are not.

## Maps, geocoding and nearby places

The assistant notices when an answer needs somewhere real — *"my sink is
leaking"*, *"find electricians near me"*, *"I need a hotel"* — and searches
OpenStreetMap for it. No API key is involved; Nominatim and Overpass are free
community services, so their usage policies are enforced by the clients.

| Endpoint | Purpose |
| -------- | ------- |
| `POST /api/v1/location/geocode` | Address → coordinates |
| `POST /api/v1/location/reverse-geocode` | Coordinates → address |
| `POST /api/v1/location/search` | Free-text place search on the map |
| `POST /api/v1/location/nearby` | Businesses of a category around a point |
| `GET`/`DELETE /api/v1/location/me` | The location held for me |
| `GET /api/v1/location/history` | My nearby searches (paginated, searchable) |
| `GET /api/v1/location/history/statistics` | Totals, cache hits, top searches |
| `DELETE /api/v1/location/history` | Clear my location history |

```bash
curl -X POST localhost:8000/api/v1/location/nearby -H "Authorization: Bearer <token>" \
  -H 'Content-Type: application/json' \
  -d '{"category":"plumber","latitude":24.8607,"longitude":67.0011,"radius_meters":3000}'
```

### The pipeline

```
message → place intent → where? → cache → Overpass → rank → grounded answer → history
              ↓ no            ↓ unknown
        ordinary turn      ask for a location
```

**Intent** is decided the same way web search is: rules first, a small
classifier only for the ambiguous middle. `SYMPTOM_KEYWORDS` is what turns a
complaint into a trade — a leaking sink means a plumber, flickering lights mean
an electrician, a broken-down car means a mechanic — so the user never has to
name the profession they need.

**Where** resolves in order: coordinates on the request, an address to geocode,
the coordinates last recorded for the user, then the city on their profile. If
none of those exist the assistant asks for a location instead of guessing, and
that turn is not persisted — nothing has been answered yet. Coordinates from a
successful search are remembered, so the next *"…and a pharmacy?"* needs no
second prompt. `DELETE /location/me` forgets them.

**Searching** builds an Overpass QL query from the category's tag selectors —
`nwr["amenity"="pharmacy"](around:3000,lat,lon); out center tags 60;` — and
requests centroids so ways and relations (a hospital campus, a mall) come back
with a usable point, not just nodes. Unnamed elements are dropped.

**Ranking** blends proximity (0.55), how completely the entry is described
(0.30) and how established the place looks (0.15). Completeness matters because
an OpenStreetMap entry with a phone number and opening hours is far more useful
than a bare name 50 m closer. `sort_by` overrides the blend with plain
`distance`, `rating` or `name`. `open_now` drops places whose hours say they are
closed but keeps those that do not say — hours coverage is patchy, and hiding
every unmapped shop would hide most of them.

**Caching** is two-layered, like the search module: Redis for the short term,
plus the `location_cache` and `business_search_cache` tables for the long term.
Coordinates are rounded into the cache key, so callers a few metres apart share
one answer. Addresses are cached for a month, nearby results for an hour.

**Grounding** goes through `NearbyPlacesSection`, which renders the numbered
list of places with their distance, address, phone, website, hours and map link,
and instructs the model to never invent a detail that is not there. Distances
are straight-line, and the prompt says so.

### Categories

34 of them, spanning trades (`plumber`, `electrician`, `mechanic`), everyday
places (`restaurant`, `cafe`, `pharmacy`, `atm`, `supermarket`), civic ones
(`hospital`, `police_station`, `post_office`, `mosque`, `church`) and property
(`property_agency`, `rental_home`, `apartment`, `airbnb`). Each maps to one or
more OpenStreetMap tag selectors in `app/common/places.py`; the property ones
are documented approximations, since OpenStreetMap maps buildings rather than
listings. A `keyword` is enough — `"plumbing"` finds plumbers.

### Integration with chat

A place-aware turn is persisted like any other chat turn, and the search is
recorded in the location history with its centre, radius, provider, duration and
cache flag. The streaming endpoint emits `places` (or `location_required`)
before the first token, so a client can drop pins on a map while the answer is
still being written. Set `places_enabled: false` to opt a request out.

The location history is separate from the web-search history: clearing one
leaves the other intact.

### Failure handling

A provider failure degrades the turn rather than failing it — the assistant
answers from what it knows and no places are attached. Called directly, the
endpoints map errors to `400 location_required`, `404 location_not_found`,
`504 places_timeout` / `geocoding_timeout`, `429` on rate limits and
`503 maps_unavailable`.

## Favourites

A favourite is a **pointer, not a copy**: it stores which entity was saved —
its category plus the provider's identifier — with whatever payload you attach,
so a list renders later without calling that provider again.

| Endpoint | Purpose |
| -------- | ------- |
| `POST /api/v1/favorites` | Save a business, place, search, conversation, property, hotel or restaurant |
| `GET /api/v1/favorites` | List mine, filtered by `type` or matched with `q` |
| `GET /api/v1/favorites/categories` | Counts per category, largest first |
| `GET`/`PATCH`/`DELETE /api/v1/favorites/{id}` | Read, retitle or remove one |
| `DELETE /api/v1/favorites?type=&external_id=` | Un-star by provider id |
| `DELETE /api/v1/favorites` | Clear everything |

Saving the same entity twice is not an error — the second call refreshes the
title and payload, because a place whose phone number changed should update the
bookmark rather than fail with a conflict. The un-star form exists because a
client that rendered a place knows the provider's id, not ours, and should not
have to look one up to undo a single tap.

## Conversations

Beyond rename and delete, threads carry state:

| Endpoint | Purpose |
| -------- | ------- |
| `POST /api/v1/chat/conversations/{id}/archive` | Hide a finished thread |
| `POST /api/v1/chat/conversations/{id}/restore` | Bring it back |
| `PUT /api/v1/chat/conversations/{id}/pin` | Pin or unpin |
| `GET /api/v1/chat/conversations?archived=&pinned=` | Filter the listing |
| `GET /api/v1/chat/conversations/statistics` | Counts, tokens, archived, pinned |

Archiving is the middle ground between keeping a finished conversation in the
way and losing it. It also unpins: a hidden thread pinned to the top of a list
nobody sees is a contradiction. Pinned threads sort above everything else
whatever their last activity.

## Search history

Both histories — web searches and map searches — live in one table and are read
through one service, but they are separate lists to the user, so clearing one
never empties the other and neither endpoint can read the other's rows.

| Endpoint | Purpose |
| -------- | ------- |
| `GET /api/v1/search/history` | Web searches, filtered by `provider`, `cached`, `since`/`until`, `q` |
| `DELETE /api/v1/search/history/{id}` | Remove one entry |
| `DELETE /api/v1/search/history` | Clear the web history |
| `GET /api/v1/location/history` | Map searches, same filters |
| `DELETE /api/v1/location/history/{id}` | Remove one entry |

Every entry records the query, the conversation it belonged to, the provider,
the search type, coordinates and radius where relevant, how long it took, how
many results came back, and whether the answer avoided an upstream call.

## Dashboard

`GET /api/v1/dashboard` answers "what have I been doing here" in one request:
conversations owned, archived and pinned; messages written; searches split by
kind with the share served from cache; bookmarks per category; model tokens
billed; and a recent-activity feed merging the latest conversations and
searches.

Every figure is a count or a small ordered read — nothing scans the user's whole
history, so the response does not get slower the longer the account is used.

## Administration

Superuser-only, and deliberately conservative: **nothing here deletes a row**.

| Endpoint | Purpose |
| -------- | ------- |
| `GET /api/v1/admin/users` | List and search accounts, filtered by status |
| `GET /api/v1/admin/users/{id}` | One account plus what it owns |
| `POST /api/v1/admin/users/{id}/disable` | Suspend an account |
| `POST /api/v1/admin/users/{id}/enable` | Re-enable or reopen one |
| `DELETE /api/v1/admin/users/{id}` | Close an account (soft) |
| `GET /api/v1/admin/statistics` | Platform totals and this worker's counters |
| `GET /api/v1/admin/statistics/{database,cache,redis}` | Infrastructure detail |

An administrator cannot disable or close **their own** account, and the last
remaining administrator cannot be closed — the two ways an operator turns a bad
afternoon into a support ticket nobody can action. A closed account keeps every
conversation, search and bookmark it owns, so a mistaken click is undoable.

## Dependency status

`GET /api/v1/health/dependencies` probes everything the platform depends on and
splits the answer by what an outage costs:

- **Required** — PostgreSQL and Redis. Without them the service cannot answer.
- **Optional** — Groq, Tavily, Nominatim, Overpass. Their absence degrades a
  feature, not the service: a deployment with no search key still serves
  accounts and history.

A provider this deployment has not configured is reported as
`configured: false` and is not probed — nobody needs a failing check for a
feature they deliberately turned off. The endpoint is open and returns no
credentials, so an orchestrator can read it without holding any.

## Data model

Seven tables, all with a UUID primary key and `created_at`/`updated_at` in UTC.

```
users ─┬─< conversations ─< messages
       ├─< search_history
       └─< favorites

business_search_cache      location_cache        (provider caches, no owner)
```

| Table | Purpose | Notes |
| ----- | ------- | ----- |
| `users` | Accounts | Unique `email` + `username`, profile fields, flags, `last_login`, last known coordinates, `deleted_at` |
| `conversations` | Chat threads | Owned by a user; running token totals, last-activity stamp, pinned/archived state |
| `messages` | Chat turns | `role` enum, `content`, `token_count ≥ 0`; cascade-deleted with the thread |
| `search_history` | Issued queries | Category, provider, result count, duration, cache flag; map searches also carry a centre and radius |
| `favorites` | Bookmarks | Unique per `(user, type, external_id)` — which is what makes saving twice a refresh rather than a conflict; JSONB `metadata` with a GIN index |
| `business_search_cache` | Provider responses | Addressed by `cache_key`, expires via `expires_at` |
| `location_cache` | Geocoding results | Forward and reverse lookups keyed separately |
| `email_logs` | One delivery attempt each | `email_type`, `status`, provider message id, attempt count; `payload` holds non-sensitive context only — **never** the body. `user_id` is `SET NULL` so the log outlives a closed account |
| `ticket_replies` | Support conversation | `is_internal` notes are filtered in the query, never after it |

The table above covers the core and email tables. The property catalogue,
visits, support, notification, activity, image and settings tables arrived in
later milestones; their shapes are documented through the schemas in
[API.md](API.md#schema-appendix).

Deleting a user removes their conversations, messages, history and favourites
through `ON DELETE CASCADE` **and** the matching ORM cascade, so both bulk SQL
and unit-of-work deletes behave identically.

Coordinates are stored as `NUMERIC(9,6)` (≈ 0.11 m) and guarded by check
constraints; nullable pairs must be fully present or fully absent. Cache tables
derive `cache_key` as a SHA-256 digest of the normalised lookup arguments, so a
cache hit is a single unique-index probe rather than a multi-column comparison
over nullable columns.

Field limits (email, username, query, address lengths…) live in
`app.core.constants` and are imported by both the ORM columns and the pydantic
fields, so the two can never drift.

## Repositories

`BaseRepository[ModelT]` provides create / get / list / paginate / search /
update / delete plus bulk insert and bulk delete, with filtering, sorting and
pagination applied through shared helpers. Subclasses bind a model and declare
`searchable_fields`, `sortable_fields` and `filterable_fields` to bound what
clients may reach.

```python
page = await conversations.list_for_user(user_id, pagination)
page = await favorites.search_for_user(user_id, "plumb", pagination)
cached = await business_search.get_cached("plumbers", provider="overpass",
                                          latitude=24.86, longitude=67.00)
```

Filters are data, never SQL strings:

```python
from app.repositories.filters import FilterCondition, FilterOperator

await repo.paginate(pagination, filters=[
    FilterCondition("created_at", FilterOperator.GTE, cutoff),
    FilterCondition("search_type", FilterOperator.IN, ["business", "hotel"]),
])
```

`%` and `_` in user input are escaped before reaching `ILIKE`, and a filter on
a field outside the allow-list is rejected rather than silently dropped.

Repositories flush but never commit — the request-scoped session owns the
transaction. For multi-step atomic work use `app.core.database.transaction`,
which opens a `SAVEPOINT` when a transaction is already active.

Inject them with the annotated dependencies:

```python
from app.core.dependencies import UserRepositoryDep, PaginationDep

async def handler(users: UserRepositoryDep, pagination: PaginationDep): ...
```

## Schemas

Every model has `Create`, `Update`, `Response` and internal variants.
`Update` schemas are fully optional — pair them with `exclude_unset=True` for
true partial updates. `*Internal` schemas carry columns the API never returns
(`hashed_password`, `cache_key`) and must not be used as response models.

## Response envelope

Every endpoint — success or failure — answers with the same structure:

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {},
  "meta": { "request_id": "…" }
}
```

Errors set `success: false`, `data: null` and add `meta.error`:

```json
{
  "success": false,
  "message": "Request validation failed.",
  "data": null,
  "meta": {
    "request_id": "…",
    "error": {
      "code": "validation_error",
      "message": "Request validation failed.",
      "details": [{ "field": "query.page", "message": "…", "type": "…" }]
    }
  }
}
```

Build envelopes with `app.utils.response.success_response` /
`paginated_response`, and raise the typed errors from `app.core.exceptions`
(`NotFoundError`, `ConflictError`, `ValidationFailedError`, …) — the registered
handlers take care of the wire format.

## Configuration

All settings are read from the environment (`.env` locally) and validated by
`app.core.config.Settings`. See `.env.example` for the full list. Two derived
values matter operationally:

- `async_database_url` rewrites the Neon `libpq` URL for asyncpg, stripping
  `sslmode`/`channel_binding` and translating them into driver arguments.
- Pooled Neon endpoints (`…-pooler…`) automatically disable asyncpg's prepared
  statement cache, which PgBouncer cannot support.

Documentation routes (`/docs`, `/redoc`, `/openapi.json`) are disabled
automatically when `APP_ENV=production`.

Email delivery needs `MAILJET_API_KEY`, `MAILJET_SECRET_KEY`,
`MAILJET_FROM_EMAIL` and `FRONTEND_URL` at minimum — the last because every link
in every message is built from it, so it must be the address a user's browser
can reach rather than the API's own origin. `EMAIL_ENABLED=false` switches
delivery off without removing the credential. The full set is tabulated in
[API.md](API.md#configuration).

## Middleware

Registered outermost-first: request id → timing → access logging → metrics →
rate limiting → CORS → trusted hosts → security headers → gzip. Every response
carries `X-Request-ID`, `X-Process-Time-Ms`, `X-API-Version` and the
`X-RateLimit-*` headers; the request id is echoed from the caller when supplied
and appears in every log line and in `meta.request_id`.

Rate limiting sits below the logging layer so a rejection is still logged and
still carries a request id, but above anything that would cost a database round
trip — a rejected request costs one Redis `INCR`.

## Logging

Loguru with a coloured console sink plus daily-rotating file sinks in `logs/`
(`queryly_<date>.log`, `errors_<date>.log`, 30-day retention, zip-compressed).
Standard-library loggers — uvicorn, SQLAlchemy, asyncpg, httpx — are routed
through the same pipeline. Set `LOG_SERIALIZE=true` for JSON logs.

## Performance, caching and traffic management

The platform is built to hold a few thousand concurrent callers on modest
hardware. Four mechanisms do most of that work, and each of them fails open:
losing Redis costs speed, never correctness.

### Caching

`CacheService` is the one cache every service uses. Three properties are worth
knowing.

**Keys carry a version.** A cached key embeds a counter held under the scope it
belongs to — a user, a conversation, the deployment. Invalidating a scope
increments that counter and every key built from it becomes unreachable at
once, so "forget everything about this user" is one `INCR` rather than a `SCAN`
across the keyspace. A cache namespace added later is invalidated correctly
without anyone remembering to extend a delete list.

**Absence is cacheable.** A miss that costs a database round trip is worth
remembering, so a factory that legitimately returns nothing stores a sentinel
and reads back as `None` without a second query.

**Nothing raises.** A read that cannot reach Redis is a miss, a failed write is
dropped, a failed invalidation is logged. The database is always the source of
truth; the cache only decides how often it is asked.

| What | Namespace | Default TTL | Invalidated by |
| ---- | --------- | ----------- | -------------- |
| Public profiles | `profile:public` | `PROFILE_CACHE_TTL_SECONDS` | any write to that account |
| Conversation listings | `conversation:list` | `CONVERSATION_CACHE_TTL_SECONDS` | create, rename, new exchange, delete |
| Search & location history | `search:history`, `location:history` | `HISTORY_CACHE_TTL_SECONDS` | a new search |
| Health reports | `health` | `HEALTH_CACHE_TTL_SECONDS` | time |
| Model answers (opt-in) | `chat:completion` | `CHAT_CACHE_TTL_SECONDS` | time; off unless `CHAT_CACHE_ENABLED` |

Alongside these sit the caches the feature modules already owned: Tavily
results, geocoding, reverse geocoding and nearby searches, each with their own
TTL and a durable table behind Redis.

### Rate limiting

Counters live in Redis, so the limit a caller sees is the same behind two
workers as behind twenty. Every request is counted twice — once per minute,
once per hour — against both the **address** it came from (middleware, before
anything expensive runs) and, on the chat, search and location routers, the
**account** it belongs to. An address is a rough identity; one office behind
one NAT should not share a budget for the endpoints that spend money per call.

A rejection is a `429` in the standard envelope carrying `Retry-After` and
`X-RateLimit-Limit`/`-Remaining`/`-Reset`. Allowed responses carry the same
`X-RateLimit-*` headers, so a client can pace itself before being told to.

```
RATE_LIMIT_PER_MINUTE=120     RATE_LIMIT_AI_PER_MINUTE=20
RATE_LIMIT_PER_HOUR=3000      RATE_LIMIT_AI_PER_HOUR=300
```

Health probes are never limited — they have to work precisely when the service
is under pressure. Proxy headers are believed only when
`RATE_LIMIT_TRUST_PROXY_HEADERS` says a proxy is really in front, otherwise any
caller could rotate `X-Forwarded-For` and mint a fresh allowance per request.

### Request de-duplication

Two different problems, two different answers. A **double-submitted** chat or
search — the same caller, the same payload, still in flight — is rejected with
`409 duplicate_request`; replaying it would buy a second completion and write
the same exchange twice. **Identical read-only work** from different callers is
coalesced instead: the first performs it and the others reuse the result, which
is how ten simultaneous identical searches cost one upstream call.

### Background maintenance

Five jobs keep storage bounded: abandoned conversations, expired provider-cache
rows, aged search history, rotated log files and orphaned uploads. They run
through FastAPI's `BackgroundTasks` after a response has been sent, or inline
with `{"wait": true}`. Deletes are batched so no job holds a long write
transaction; each takes a short Redis lock so four workers still do the work
once; and a job that fails is reported without stopping the others.

### Connections

One HTTP pool serves every upstream, built in `app/core/http.py`: shared limits,
a connect timeout kept separate from the read timeout, and transport retries for
connection failures only — a request that reached the server is never replayed,
so a retry cannot duplicate a side effect. Clients are opened at startup and
closed at shutdown; nothing builds one per request.

Redis retries connection errors and timeouts with exponential backoff, and a
failed health check rebuilds the pool rather than leaving a dead client in
place — rate limited, so an outage cannot turn every request into a new pool.

### Streaming

Both SSE endpoints notice a client that has gone away: the loop polls for a
disconnect between events, and a dropped connection surfaces as a
`CancelledError` that stops generation instead of paying for tokens nobody will
read. Cancellations are counted separately from completed streams in the
metrics.

## Monitoring

| Endpoint | Auth | Purpose |
| -------- | ---- | ------- |
| `GET /api/v1/system/metrics` | Superuser | Requests, durations, cache rates, upstream latency, rejections, tasks |
| `DELETE /api/v1/system/metrics` | Superuser | Reset the counters (useful right after a deploy) |
| `GET /api/v1/system/cache` | Superuser | What is cached per namespace, hit rates, Redis pool usage |
| `DELETE /api/v1/system/cache` | Superuser | Purge a namespace, or all of them |
| `GET /api/v1/system/health` | — | Deep health: dependencies plus runtime pressure |
| `POST /api/v1/system/maintenance` | Superuser | Run the housekeeping jobs |

```bash
curl localhost:8000/api/v1/system/metrics -H "Authorization: Bearer <token>" | jq '.data.requests.duration'
curl localhost:8000/api/v1/system/health | jq '.data.status'
```

Metrics are held in memory and describe **one worker since it started** — which
is what a scrape consumes; aggregating across processes is the collector's job.
Recording a measurement is a dictionary update, so the hot path can afford to
record everything: request counts and durations per route template (never per
concrete path, so a thousand conversations stay one row), the slowest recent
requests with their request ids, cache hits and misses per namespace, and call
counts, latency and failures for Groq, Tavily, Nominatim and Overpass.

Percentiles come from fixed buckets, so a reported p95 is the upper edge of the
bucket it falls into rather than an exact sample — the price of not keeping
every measurement.

Logged alongside: cache misses at debug level, slow requests and slow queries
as warnings, rate-limit rejections with the subject and endpoint, and every
background-task run with what it removed.

## Development tooling

```bash
uv sync --all-extras            # runtime + dev dependencies
uv run pre-commit install       # run the same checks CI does, before committing
uv run ruff check app tests     # lint
uv run ruff format app tests    # format
uv run mypy app                 # type check
uv run pytest --cov             # tests with coverage
```

**Ruff does both linting and formatting.** Black is deliberately not
configured: two formatters over one code base eventually disagree, and Ruff's
formatter is Black-compatible, so adding Black would buy a second opinion
nobody asked for. The rule set includes docstring, security (`bandit`) and
pathlib checks; `mypy` runs in a middle-strict mode — every function in `app`
is typed, while libraries that ship no stubs are allowed to stay untyped rather
than forcing `Any` into our own signatures.

`.editorconfig` pins whitespace for everything Ruff does not own.
`.pre-commit-config.yaml` runs the linters on commit and the hermetic test
suite on push — the integration tests need PostgreSQL and Redis, which a commit
hook has no business assuming.

## Docker

```bash
cp .env.example .env            # fill in GROQ_API_KEY / SEARCH_API_KEY
docker compose up --build       # API on :8000, PostgreSQL on :5432, Redis on :6379
```

Compose runs the API against a local PostgreSQL and Redis, overriding only the
two connection URLs — inside the network they are service names, not the
managed hosts a deployed environment points at. Everything else comes from
`.env`, so a container runs the configuration a developer does.

The image is a two-stage build: dependencies are installed into a virtual
environment in a builder stage, and the runtime stage copies that environment
in, so the shipped image carries no compiler, no `uv` and no lock file. It runs
as an unprivileged user and declares a liveness health check.

One worker per container. Scaling is horizontal: metrics are per-process and
the rate limiter is shared through Redis, so N containers behave like one
service rather than N services with N different limits.

## Migrations

```bash
uv run alembic revision --autogenerate -m "add users table"
uv run alembic upgrade head
uv run alembic check          # fails if the models drifted from the schema
uv run alembic downgrade base # drop everything, including the enum types
```

Models must be exported from `app/models/__init__.py` to be visible to
autogenerate. Check constraints are declared with short names
(`title_not_blank`); the metadata naming convention prepends the table.
PostgreSQL enum types created by a migration are not dropped automatically —
the initial revision drops them explicitly so the migration re-applies cleanly.

## Operations

```bash
uv run python scripts/check_connections.py   # verify Neon + Upstash reachability
./scripts/run_dev.sh                         # reload server
./scripts/run_prod.sh                        # multi-worker server
./scripts/lint.sh                            # format, lint and test
uv run pytest                                # tests only
```

The default suite runs without a live database or cache: infrastructure is
stubbed via dependency overrides, and the caching, rate-limiting and metrics
units run against an in-memory Redis double — including one that fails every
command, which is how the fail-open behaviour is checked. The integration tests
need a reachable PostgreSQL and Redis and are opt-in — each runs inside a
transaction that is rolled back, and every suite cleans up the Redis keys it
wrote, so they leave nothing behind:

```bash
QUERYLY_DB_TESTS=1 uv run pytest              # everything
QUERYLY_DB_TESTS=1 uv run pytest tests/test_users_api.py
```

**No test ever sends an email.** `tests/test_email_units.py` drives the Mailjet
transport against a stand-in for the vendor client, and the Resend transport
through an `httpx` mock transport, so both retry policies and both error
readings — including Mailjet's per-message failure inside a `200` — are
exercised over the real code path without a socket. `tests/test_email_api.py`
replaces the dispatcher's `deliver` with a recorder — which doubles as the
assertion surface, since a test asks *what did this endpoint queue, to whom* —
and stubs both transports' `send` as well, because the re-engagement campaigns
send inline rather than through the dispatcher. A real credential in the
environment therefore cannot turn a test run into an outbound mailing.

Underneath both, `tests/conftest.py` neutralises the dispatcher's `deliver` for
**every** test as a floor — several modules register accounts without thinking
about email, and none of them should be able to reach a provider or fire a
background task against a transaction the test is about to roll back. The
module-level recorders patch the same name afterwards and win, so they still
see everything.

A verification code is read out of that recorder rather than out of an inbox,
which is also the only place it exists: no endpoint returns one.

## Startup behaviour

**Configuration is checked before anything connects.** A production deployment
carrying a placeholder secret, running with `DEBUG` on, serving wildcard CORS
or with rate limiting switched off refuses to start, and says which of those it
was. Outside production the same findings are warnings — a developer running
without an AI key is not misconfigured, just not using chat today. Everything
checked is answerable from the settings alone, which is what lets it run first.

A database or Redis outage does **not** abort startup. The failure is logged,
the service keeps serving, and `/api/v1/health` reports the failing component
(`degraded`, or `unhealthy` when everything is down) so orchestrators can tell
a crash apart from a degraded dependency. `/api/v1/health/ready` returns `503`
whenever any component is unhealthy.

Shutdown runs in the reverse order — upstream clients first so no new work is
issued, then the datastores — and each close is guarded, so one client failing
to shut down cleanly cannot strand the connections behind it.

## Security notes

- `.env` is git-ignored; commit only `.env.example`.
- Secrets never reach the logs: sensitive headers are redacted and connection
  reports expose hostnames only.
- `SECRET_KEY`/`JWT_SECRET` sign every token; production refuses to start with
  a key shorter than 32 characters. Rotating the key invalidates all
  outstanding tokens.
- **SQL injection** is handled by the data-access layer, not by scrubbing
  input: every query is a SQLAlchemy construct with bound parameters, so a
  value never becomes SQL. The one place user input selects *structure* rather
  than a value — sorting and filtering — matches the field name against a
  declared allow-list before it can reach a statement.
- **XSS** is a rendering problem and this service renders no HTML. What it does
  do is refuse to be a convenient store for someone else's payload:
  `app/core/sanitization.py` strips script-like fragments and control
  characters from stored text while leaving ordinary punctuation alone, so
  `O'Brien` keeps their apostrophe.
- Text that reaches a log line or a header is stripped of newlines, so no
  caller can forge a second entry; filenames derived from user input are
  reduced to a single path segment.
- Rate limits, per-account and per-address, bound both abuse and upstream
  spend; identical in-flight requests are rejected rather than executed twice.
- **Reset tokens are stored as digests, never in the clear**, so a database read
  is not equivalent to reading somebody's inbox, and the token never reaches a
  log line or the delivery log. The one exception is deliberate: outside
  production the reset token comes back in the response body so the flow can be
  completed without a mailbox. It is withheld in production.
- **Verification codes are stored as digests too**, and for a sharper reason: a
  six-digit code has a million possibilities, so a readable column would be
  equivalent to reading the user's inbox. The code is never logged, never
  returned by an endpoint, and never written to the delivery log. Length is not
  what makes it safe — the caps are: five wrong guesses burn it, six codes an
  hour is the ceiling, and the confirm endpoint is authenticated so both are
  anchored to one account.
- **Verification is recorded, not enforced.** `is_verified` says whether the
  address behind an account has been proven; nothing gates sign-in on it, and
  the re-engagement campaigns do not filter on it. An unconfirmed address is
  still mailed, which is worth weighing against sender reputation.
