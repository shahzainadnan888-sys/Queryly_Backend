# Queryly Backend API Documentation

**Version 1.0.0 · API `v1`**

> This document describes **only what is implemented**. Every endpoint, field, enum value and
> example below was extracted from the live OpenAPI schema of a running server and verified
> against real responses. If something is not documented here, it does not exist in the backend.

**106 endpoints across 21 tags.**

---

## Table of contents

| Section | Contents |
| --- | --- |
| [Overview](#overview) | What the service is, base URL, technology stack |
| [Conventions](#conventions) | Headers, response envelope, pagination, errors, rate limits |
| [Authentication](#authentication) | Registration, JWT, refresh rotation, sessions, flows |
| **Modules** | |
| [Authentication endpoints](#module--authentication) | 12 |
| [Users](#module--users) | 8 |
| [Settings, onboarding & app config](#module--settings-onboarding--app-config) | 5 |
| [AI Chat](#module--ai-chat) | 19 |
| [Web Search](#module--web-search) | 6 |
| [Maps & Places](#module--maps--places) | 10 |
| [Properties](#module--properties) | 5 |
| [Property Visits](#module--property-visits) | 5 |
| [Customer Support](#module--customer-support) | 11 |
| [Company](#module--company) | 2 |
| [Notifications](#module--notifications) | 6 |
| [Activity](#module--activity) | 3 |
| [Uploads](#module--uploads) | 3 |
| [Image Generation](#module--image-generation) | 5 |
| [Favourites](#module--favourites) | 7 |
| [Dashboard](#module--dashboard) | 1 |
| [Health & Meta](#module--health--meta) | 7 |
| [Administration](#module--administration) | 13 |
| [Operations](#module--operations) | 6 |
| **Reference** | |
| [Streaming (SSE)](#streaming-sse) | Chat and search streams, verified event traces |
| [File uploads](#file-uploads) | Formats, limits, validation |
| [Enumerations](#enumerations) | Every enum the API accepts or returns |
| [Frontend integration guide](#frontend-integration-guide) | Flows and patterns |
| [Project structure](#project-structure) | Backend layout |
| [Changelog](#changelog) | |

---

## Overview

Queryly is an AI-powered customer-support and search platform. Its first business domain is
**real estate** in Pakistan.

| Area | What it does |
| --- | --- |
| **AI Chat** | Conversations backed by Groq — whole or streamed token by token — with message editing, reply regeneration and per-completion usage accounting |
| **Web Search** | The assistant decides for itself whether a question needs the live web, searches through Tavily only when it does, and answers from cited sources |
| **Maps & Places** | Geocoding, reverse geocoding and nearby business search over OpenStreetMap (Nominatim + Overpass) |
| **Properties** | A catalogue of listings with filtered search and *scored* recommendations |
| **Customer Support** | Tickets, complaints, refunds, escalation to a human, and an answered-questions library |
| **Platform** | Notifications, an audit timeline, file uploads, AI image generation and per-account settings |

### Base URL

| Environment | Base URL |
| --- | --- |
| Local development | `http://localhost:8000` |

Every versioned route sits behind `/api/v1`. Read the prefix at runtime from
`GET /api/v1/app/config` → `api_prefix` rather than hard-coding it.

`GET /` (service root) and the documentation URLs sit **outside** the version prefix.

### Interactive documentation

| URL | What |
| --- | --- |
| `/docs` | Swagger UI — use **Authorize** and paste an access token |
| `/redoc` | ReDoc |
| `/openapi.json` | Raw OpenAPI 3.1 schema |

### API version

`v1`. The running application version is reported by `GET /api/v1/version` and in the
`X-API-Version` header on every response.

### Technology stack

| Layer | Technology |
| --- | --- |
| Runtime | Python 3.13 |
| Framework | FastAPI + Uvicorn |
| ORM / migrations | SQLAlchemy 2.0 (async), Alembic |
| Database | PostgreSQL (Neon) |
| Cache | Redis (Upstash) |
| Validation | Pydantic v2 |
| Auth | JWT (PyJWT), Argon2id password hashing |
| AI | Groq |
| Web search | Tavily |
| Maps | OpenStreetMap — Nominatim (geocoding), Overpass (places) |
| Images | Pollinations, behind a provider abstraction |
| HTTP client | httpx |
| Logging | Loguru |

---

## Conventions

### Common headers

**Request**

| Header | Required | Description |
| --- | --- | --- |
| `Authorization` | On protected routes | `Bearer <access_token>` |
| `Content-Type` | On JSON bodies | `application/json` |
| `Content-Type` | On uploads | `multipart/form-data` |
| `X-Request-ID` | Optional | Your own correlation id; echoed back and written into every log line for the request |
| `User-Agent` | Optional | Recorded against the session and the activity timeline |

**Response** — present on every response:

| Header | Example | Meaning |
| --- | --- | --- |
| `X-Request-ID` | `8f3ed4c7-766b-472c-83f0-64ea847dd185` | Correlation id. **Quote this in a bug report.** |
| `X-API-Version` | `1.0.0` | Running application version |
| `X-Process-Time-Ms` | `665.14` | Server-side processing time |
| `X-RateLimit-Limit` | `120` | Requests allowed in the current window |
| `X-RateLimit-Remaining` | `119` | Requests left |
| `X-RateLimit-Reset` | `60` | Seconds until the window resets |
| `Retry-After` | `30` | **Only on 429.** Seconds to wait. |
| `X-Content-Type-Options` | `nosniff` | |
| `X-Frame-Options` | `DENY` | |
| `Referrer-Policy` | `strict-origin-when-cross-origin` | |
| `Cross-Origin-Opener-Policy` | `same-origin` | |
| `Cross-Origin-Resource-Policy` | `same-origin` | |
| `Permissions-Policy` | `geolocation=(), microphone=(), camera=(), payment=()` | |

Responses over 1000 bytes are gzip-compressed.

### Response format

**Every JSON endpoint returns the same envelope.** The only exceptions are the two
streaming endpoints, which return `text/event-stream`.

```json
{
  "success": true,
  "message": "Human-readable outcome.",
  "data": {},
  "meta": { "request_id": "8f3ed4c7-766b-472c-83f0-64ea847dd185" }
}
```

| Field | Type | Description |
| --- | --- | --- |
| `success` | boolean | `true` on success, `false` on every error |
| `message` | string | Human-readable outcome. Safe to surface in a toast. |
| `data` | object \| array \| null | The payload. **Always `null` on an error.** |
| `meta` | object | Always `request_id`; plus `pagination` on list endpoints and `error` on failures |

> **Frontend tip.** Write one response interceptor that unwraps `data` and throws when
> `success === false`, reading `meta.error.code` for the machine-readable reason. Nothing else
> in your codebase should need to know the envelope exists.

### Pagination

List endpoints accept:

| Parameter | Type | Default | Constraints | Description |
| --- | --- | --- | --- | --- |
| `page` | integer | `1` | ≥ 1 | 1-based page number |
| `page_size` | integer | `20` | 1–100 | Items per page |
| `sort_by` | string | — | Per-endpoint allow-list | Field to sort on |
| `sort_order` | string | `asc` | `asc` \| `desc` | Sort direction |

Metadata comes back in `meta.pagination`:

```json
{
  "success": true,
  "message": "Properties retrieved.",
  "data": ["…"],
  "meta": {
    "request_id": "b425c154-9a9e-4226-9aad-c00150447322",
    "pagination": {
      "page": 1,
      "page_size": 20,
      "total_items": 123,
      "total_pages": 7,
      "has_next": true,
      "has_previous": false
    }
  }
}
```

> Sorting on a field outside an endpoint's allow-list returns **400 `bad_request`** rather than
> being silently ignored.

### Error response format

Errors keep the envelope, with `success: false` and `data: null`:

```json
{
  "success": false,
  "message": "The requested property was not found.",
  "data": null,
  "meta": {
    "request_id": "e860d4ae-4b5b-43de-85e3-056f51a64bc1",
    "error": {
      "code": "property_not_found",
      "message": "The requested property was not found.",
      "details": null
    }
  }
}
```

| Field | Type | Description |
| --- | --- | --- |
| `meta.error.code` | string | **Stable and machine-readable.** Branch on this, never on `message`. |
| `meta.error.message` | string | Human-readable. Safe to display. |
| `meta.error.details` | any \| null | Structured context — an array of field errors on a 422, an object elsewhere |

**Validation errors (422)** carry one `details` entry per rejected field:

```json
{
  "success": false,
  "message": "Request validation failed.",
  "data": null,
  "meta": {
    "request_id": "6073a8db-dcdf-46a3-a357-ff283589d422",
    "error": {
      "code": "validation_error",
      "message": "Request validation failed.",
      "details": [
        { "field": "body.email",    "message": "String should have at least 3 characters", "type": "string_too_short" },
        { "field": "body.password", "message": "Field required",                            "type": "missing" }
      ]
    }
  }
}
```

`field` is a dotted path prefixed by its location — `body.email`, `query.page`, `path.user_id`.
Map these straight onto your form fields.

### HTTP status codes

| Code | When |
| --- | --- |
| `200 OK` | Successful read, update or delete |
| `201 Created` | A resource was created — register, upload, book a visit, raise a ticket, generate an image |
| `400 Bad Request` | Malformed or semantically invalid request; unsupported sort field |
| `401 Unauthorized` | Missing, malformed, expired or revoked credentials |
| `403 Forbidden` | Authenticated but not permitted; deactivated account |
| `404 Not Found` | Resource missing — **or owned by another account** (see note below) |
| `409 Conflict` | Duplicate email/username, double booking, already-settled refund, in-flight duplicate request |
| `413 Content Too Large` | Upload over the size limit |
| `422 Unprocessable Content` | Validation failed |
| `429 Too Many Requests` | Rate limit exceeded. Carries `Retry-After`. |
| `500 Internal Server Error` | Unhandled failure |
| `502 Bad Gateway` | An upstream provider failed (Groq, Tavily, Nominatim, Overpass, image provider) |
| `503 Service Unavailable` | Database, cache or a dependency is down |
| `504 Gateway Timeout` | An upstream provider did not answer in time |

> **404 vs 403.** Asking for a resource owned by someone else returns **404, not 403**. A 403
> would confirm the identifier is real and let an attacker enumerate other customers' tickets,
> conversations and bookings.

### Error codes

Every value `meta.error.code` can take:

| Group | Codes |
| --- | --- |
| **Generic** | `bad_request`, `validation_error`, `unauthorized`, `forbidden`, `not_found`, `conflict`, `rate_limited`, `unprocessable_entity`, `internal_error`, `service_unavailable`, `database_error`, `cache_error`, `external_service_error` |
| **Authentication** | `invalid_credentials`, `user_already_exists`, `user_not_found`, `weak_password`, `invalid_token`, `expired_token`, `revoked_token`, `inactive_user` |
| **Uploads** | `invalid_image`, `file_too_large`, `unsupported_file_type`, `upload_not_found` |
| **Chat** | `conversation_not_found`, `ai_provider_error`, `ai_timeout`, `ai_rate_limited`, `ai_unavailable` |
| **Web search** | `search_provider_error`, `search_timeout`, `search_rate_limited`, `search_unavailable`, `no_search_results` |
| **Maps** | `geocoding_error`, `geocoding_timeout`, `geocoding_rate_limited`, `places_error`, `places_timeout`, `location_required`, `location_not_found`, `no_places_found`, `maps_unavailable` |
| **Real estate** | `property_not_found`, `property_unavailable`, `visit_not_found`, `visit_already_booked`, `invalid_visit_slot`, `ticket_not_found`, `ticket_closed`, `complaint_not_found`, `refund_not_found` |
| **Platform** | `notification_not_found`, `image_not_found`, `image_generation_failed` |
| **Traffic** | `too_many_requests`, `duplicate_request`, `maintenance_failed` |

### Rate limits

Every request is counted **per IP address** and, once signed in, **per account** — in both a
per-minute and a per-hour window.

| Scope | Per minute | Per hour |
| --- | --- | --- |
| General | 120 | 3,000 |
| AI endpoints (`/chat`, `/search`, `/location`) | 20 | 300 |

On a 429, read `Retry-After` and back off:

```json
{
  "success": false,
  "message": "Too many requests. Please slow down and retry shortly.",
  "data": null,
  "meta": {
    "request_id": "0f5c…",
    "error": { "code": "too_many_requests", "message": "…", "details": { "limit": 20 } }
  }
}
```

### Request de-duplication

`POST /api/v1/chat` and `POST /api/v1/search` reject an **identical request from the same
account while the first is still running**, with `409 duplicate_request`. A double-tap would
otherwise buy a second completion and write the same exchange into the transcript twice.
Disable your submit button while a request is in flight.

### Environment requirements

A frontend needs only the base URL. For reference, the backend requires:

| Variable | Required | Purpose |
| --- | --- | --- |
| `SECRET_KEY` | ✅ | JWT signing key |
| `DATABASE_URL` | ✅ | PostgreSQL connection string |
| `REDIS_URL` | ✅ | Redis connection string |
| `GROQ_API_KEY` | For chat | AI provider |
| `TAVILY_API_KEY` | For web search | Search provider (alias: `SEARCH_API_KEY`) |
| `FRONTEND_URL` | For emails | Base URL used to build reset and verification links |
| `CORS_ORIGINS` | Recommended | Allowed browser origins |
| `MAX_UPLOAD_SIZE_MB` | Optional | Upload ceiling (default `5`) |
| `ACCESS_TOKEN_EXPIRE_MINUTES` | Optional | Default `30` |
| `REFRESH_TOKEN_EXPIRE_DAYS` | Optional | Default `30` |

Which features are actually wired up is exposed at `GET /api/v1/app/config` → `features`.
Check it rather than assuming.

---

## Authentication

Queryly uses **email + password** with JWT bearer tokens. There is no OAuth, no social
sign-in and no magic link.

### The two tokens

| Token | Lifetime | Sent as | Purpose |
| --- | --- | --- | --- |
| **Access token** | 30 minutes | `Authorization: Bearer <token>` | Authorises every protected request |
| **Refresh token** | 30 days | JSON body of `POST /auth/refresh` | Exchanged for a new pair. **Never** sent in the `Authorization` header. |

Both are returned together by `/auth/register`, `/auth/login` and `/auth/refresh`.

### Refresh rotation — read this

Refreshing **rotates**. The refresh token you present is spent as the new pair is issued, so
each refresh token works exactly once.

Rotation is settled against the **database**, not the cache. Two consequences:

1. A **replayed** refresh token is refused with `401 revoked_token` for its whole 30-day life,
   not just until a cache entry expires. Presenting one twice is a signal the token leaked.
2. A cache flush **cannot** resurrect a session someone signed out of.

> **Frontend tip.** Serialise your refreshes. If two tabs refresh with the same token
> concurrently, one wins and the other gets `401 revoked_token`. Use a shared promise, a mutex,
> or a `BroadcastChannel` so only one refresh is ever in flight per browser.

### Password strength

Enforced on register, reset and change. A password must be **8–128 characters** and contain
**all four** of: uppercase, lowercase, a digit, a special character. Failures return
`422 weak_password`.

Passwords are hashed with **Argon2id**. Digests are upgraded transparently on sign-in when the
parameters change.

### Registration and sign-in flow

```
┌──────────┐                                   ┌─────────┐
│ Frontend │                                   │ Backend │
└────┬─────┘                                   └────┬────┘
     │  POST /auth/register  {email, username,      │
     │        password, full_name?}                 │
     ├─────────────────────────────────────────────►│
     │                                              │ • unique email + username
     │                                              │ • password strength
     │                                              │ • Argon2id hash
     │                                              │ • create account (role=user)
     │                                              │ • record session row
     │  201 {access_token, refresh_token, user}     │
     │◄─────────────────────────────────────────────┤
     │                                              │
     │  ── store tokens, set Authorization header ──│
     │                                              │
     │  GET /api/v1/users/me                        │
     │  Authorization: Bearer <access>              │
     ├─────────────────────────────────────────────►│
     │  200 {profile}                               │
     │◄─────────────────────────────────────────────┤
```

### Access-token expiry and refresh flow

```
     │  GET /api/v1/chat/conversations               │
     │  Authorization: Bearer <expired access>       │
     ├──────────────────────────────────────────────►│
     │  401 {code: "expired_token"}                  │
     │◄──────────────────────────────────────────────┤
     │                                               │
     │  POST /auth/refresh {refresh_token}           │
     ├──────────────────────────────────────────────►│
     │                                               │ • verify signature + expiry
     │                                               │ • look up the session row
     │                                               │ • REVOKE it (rotation)
     │                                               │ • issue + record a new pair
     │  200 {access_token, refresh_token}            │
     │◄──────────────────────────────────────────────┤
     │                                               │
     │  ── replace BOTH tokens, retry the request ───│
     │                                               │
     │  (presenting the OLD refresh token again)     │
     ├──────────────────────────────────────────────►│
     │  401 {code: "revoked_token"}  ← replay        │
     │◄──────────────────────────────────────────────┤
```

### Password reset flow

```
     │  POST /auth/forgot-password {email}           │
     ├──────────────────────────────────────────────►│
     │                                               │ • spend any outstanding link
     │                                               │ • issue opaque token (30 min)
     │                                               │ • "email" it (logged today)
     │  200 {email_sent: true, expires_in: 1800,     │
     │       reset_token: "…" }  ← non-production    │
     │◄──────────────────────────────────────────────┤
     │                                               │
     │  POST /auth/reset-password {token,            │
     │        new_password}                          │
     ├──────────────────────────────────────────────►│
     │                                               │ • validate + spend the token
     │                                               │ • hash the new password
     │                                               │ • REVOKE EVERY SESSION
     │  200 {detail, sessions_revoked: 3}            │
     │◄──────────────────────────────────────────────┤
```

The response to `forgot-password` is **identical whether or not the address is registered**, so
the endpoint cannot be used to discover accounts.

### Email verification flow

```
     │  POST /auth/verify-email/request  (authed)    │
     ├──────────────────────────────────────────────►│
     │                                               │ • spend any outstanding link
     │                                               │ • issue opaque token (48 h),
     │                                               │   recording the address
     │  200 {email_sent, already_verified,           │
     │       verification_token}  ← non-production   │
     │◄──────────────────────────────────────────────┤
     │                                               │
     │  POST /auth/verify-email {token}   (public)   │
     ├──────────────────────────────────────────────►│
     │  200 {user with is_verified: true}            │
     │◄──────────────────────────────────────────────┤
```

`POST /auth/verify-email` is **public** — the link is followed from an email client, which
carries no access token.

A link records the address it was issued for. Change your email afterwards and the outstanding
link stops working (`401 invalid_token`) rather than verifying the new address.

### Mock email delivery

**No mail transport is wired up.** Reset and verification links are written to the application
log at `INFO`:

```
[mock email] to=user@example.com subject='Reset your Queryly password' link=http://localhost:3000/reset-password?token=…
```

Outside production the raw token is **also returned in the response body**
(`reset_token` / `verification_token`) so the flow can be completed locally. In production both
fields are `null`.

### Authorization — roles

| Role | Grants |
| --- | --- |
| `user` | Their own data. The default for every new account. |
| `support_agent` | Reserved for staff who act on support records they do not own. |
| `admin` | Everything, including `/admin/*` and the superuser-only operations routes. |

`role` is the **single source of truth**. The `is_superuser` field returned on user payloads is
*derived* from it (`role == "admin"`) and cannot disagree with it.

An **administrator is admitted anywhere a lower role is**, without being listed on each route.

### Protected routes

Every endpoint requires `Authorization: Bearer <access_token>` **except** these:

| Public endpoint | Why |
| --- | --- |
| `GET /` · `GET /api/v1` | Service identity |
| `GET /api/v1/health` (+ `/live`, `/ready`, `/dependencies`) | Orchestrator probes |
| `GET /api/v1/version` | Build metadata |
| `GET /api/v1/app/config` | A client needs it before anyone signs in |
| `POST /api/v1/auth/register` · `login` · `refresh` · `forgot-password` · `reset-password` · `verify-email` | The credential flows themselves |
| `GET /api/v1/properties` (+ `/facets`, `/{id}`), `POST /properties/search`, `POST /properties/recommend` | Browse before signing up |
| `GET /api/v1/support/faqs` (+ `/categories`) | Public help centre |
| `GET /api/v1/company` (+ `/branches`) | Footer and contact page |
| `GET /api/v1/system/health` | Orchestrator health scrape — hostnames redacted |

Deactivated accounts get `403 inactive_user` on every protected route.

---

## Module · Authentication

`/api/v1/auth` — 12 endpoints.

| Method | Path | Auth | Summary |
| --- | --- | --- | --- |
| `POST` | `/auth/register` | — | Register an account |
| `POST` | `/auth/login` | — | Sign in |
| `POST` | `/auth/refresh` | — | Refresh the token pair |
| `POST` | `/auth/logout` | ✅ | Sign out |
| `GET` | `/auth/me` | ✅ | Get the current user |
| `POST` | `/auth/change-password` | ✅ | Change the current password |
| `POST` | `/auth/forgot-password` | — | Request a password reset |
| `POST` | `/auth/reset-password` | — | Reset a password |
| `POST` | `/auth/verify-email/request` | ✅ | Request a verification link |
| `POST` | `/auth/verify-email` | — | Confirm an email address |
| `GET` | `/auth/sessions` | ✅ | List my sessions |
| `POST` | `/auth/sessions/revoke-all` | ✅ | Sign out everywhere |

---

### `POST /api/v1/auth/register`

Creates an account and signs the new user in. **Public.** → `201 Created`

**Request body — `RegisterRequest`**

| Field | Type | Required | Constraints | Description |
| --- | --- | --- | --- | --- |
| `email` | string | ✅ | ≤ 320 chars, valid email | Stored lower-cased |
| `username` | string | ✅ | 3–50, `^[a-zA-Z0-9][a-zA-Z0-9._-]*$` | Unique handle |
| `password` | string | ✅ | 8–128, all four character classes | Plaintext; hashed before storage |
| `full_name` | string \| null | — | ≤ 120 | Optional display name |

```bash
curl -X POST http://localhost:8000/api/v1/auth/register \
  -H 'Content-Type: application/json' \
  -d '{
    "email": "mubashir@example.com",
    "username": "mubashir",
    "password": "Str0ng!Passw0rd",
    "full_name": "Mubashir Gul"
  }'
```

**`201` — `AuthenticatedResponse`**

```json
{
  "success": true,
  "message": "Account created successfully.",
  "data": {
    "access_token": "eyJhbGciOiJIUzI1NiIs…",
    "refresh_token": "eyJhbGciOiJIUzI1NiIs…",
    "token_type": "bearer",
    "expires_in": 1800,
    "refresh_expires_in": 2592000,
    "user": {
      "id": "6f1c9a2e-1f4b-4a2c-9c3d-8b7a5e2f1d90",
      "email": "mubashir@example.com",
      "username": "mubashir",
      "full_name": "Mubashir Gul",
      "is_active": true,
      "is_verified": false,
      "role": "user",
      "is_superuser": false,
      "onboarding_completed": false,
      "last_login": null,
      "created_at": "2026-08-05T20:14:22.481Z",
      "updated_at": "2026-08-05T20:14:22.481Z"
    }
  },
  "meta": { "request_id": "…" }
}
```

**Errors** — `409 user_already_exists` (email or username taken) · `422 validation_error` ·
`422 weak_password`

> **Frontend notes.** `expires_in` and `refresh_expires_in` are **seconds**. Compute absolute
> expiry once at receipt rather than re-deriving it. A new account has
> `onboarding_completed: false` — send them through the onboarding flow.

---

### `POST /api/v1/auth/login`

Verifies credentials and returns a token pair. **Public.**

**Request body — `LoginRequest`**

| Field | Type | Required | Constraints | Description |
| --- | --- | --- | --- | --- |
| `email` | string | ✅ | 3–320 | Email address **or username** |
| `password` | string | ✅ | 1–1024 | Clear-text password |

```bash
curl -X POST http://localhost:8000/api/v1/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"email": "mubashir@example.com", "password": "Str0ng!Passw0rd"}'
```

**`200`** — same `AuthenticatedResponse` shape as register.

**Errors** — `401 invalid_credentials` · `403 inactive_user`

> An unknown account and a wrong password are reported **identically**, and the password is
> verified even when no account matches, so neither the error nor the response time reveals
> whether an address is registered. Do not try to distinguish them in your UI.

---

### `POST /api/v1/auth/refresh`

Exchanges a refresh token for a new pair, rotating the old one. **Public** — it authenticates
with the refresh token in the body, not a header.

**Request body — `RefreshTokenRequest`**

| Field | Type | Required | Description |
| --- | --- | --- | --- |
| `refresh_token` | string | ✅ | A valid, unrotated refresh token |

**`200` — `TokenResponse`**

```json
{
  "success": true,
  "message": "Token refreshed successfully.",
  "data": {
    "access_token": "eyJhbGciOi…",
    "refresh_token": "eyJhbGciOi…",
    "token_type": "bearer",
    "expires_in": 1800,
    "refresh_expires_in": 2592000
  },
  "meta": { "request_id": "…" }
}
```

**Errors** — `401 invalid_token` (malformed, wrong type, or names no recorded session) ·
`401 expired_token` · `401 revoked_token` (**already rotated — a replay**) · `403 inactive_user`

> **Replace both tokens.** The old refresh token is dead the moment this returns.

---

### `POST /api/v1/auth/logout`

Revokes the access token that authorised the call, and the refresh token when one is supplied.
🔒 **Auth required.**

**Request body — `LogoutRequest`**

| Field | Type | Required | Description |
| --- | --- | --- | --- |
| `refresh_token` | string \| null | — | Also end the session this token belongs to |

**`200` — `OperationResult`** → `{ "detail": "Signed out successfully." }`

> Sign-out is **best-effort**: an already-expired or unusable refresh token does not turn
> signing out into an error. Always clear local tokens regardless of the response.

---

### `GET /api/v1/auth/me`

Returns the account the access token was issued for. 🔒 **Auth required.**

**`200` — `CurrentUserResponse`**

| Field | Type | Description |
| --- | --- | --- |
| `id` | string (uuid) | Account identifier |
| `email` | string | Email address |
| `username` | string | Public handle |
| `full_name` | string \| null | Display name |
| `is_active` | boolean | Whether the account may be used |
| `is_verified` | boolean | Whether the address has been confirmed |
| `role` | `user` \| `support_agent` \| `admin` | Authorisation role |
| `is_superuser` | boolean | Derived from `role` |
| `onboarding_completed` | boolean | Whether the first-run flow is finished |
| `last_login` | string (date-time) \| null | Most recent sign-in, UTC |
| `created_at` · `updated_at` | string (date-time) | UTC |

> `GET /api/v1/users/me` returns a **richer** profile (bio, picture, location, preferences).
> Use this one for a cheap identity check, that one to render a profile page.

---

### `POST /api/v1/auth/change-password`

Replaces the password after verifying the current one. 🔒 **Auth required.**

**Request body — `ChangePasswordRequest`**

| Field | Type | Required | Constraints |
| --- | --- | --- | --- |
| `current_password` | string | ✅ | 1–1024 |
| `new_password` | string | ✅ | 8–128, all four character classes, must differ from the current one |

**`200` — `PasswordChangeResult`**

```json
{
  "success": true,
  "message": "Password changed successfully.",
  "data": {
    "detail": "Password changed successfully. Other devices have been signed out.",
    "sessions_revoked": 2
  },
  "meta": { "request_id": "…" }
}
```

**Errors** — `401 invalid_credentials` (wrong current password) · `422 weak_password`

> **Every other session is ended.** If the password was changed because it was compromised,
> leaving the attacker's refresh token alive would defeat the point. The caller's own **access**
> token keeps working until it expires; their **refresh** token does not — so either keep the
> pair you already hold until it expires, or sign in again. Show `sessions_revoked` to the user.

---

### `POST /api/v1/auth/forgot-password`

Issues a single-use reset link. **Public.**

**Request body — `ForgotPasswordRequest`** → `{ "email": "user@example.com" }`

**`200` — `PasswordResetIssued`**

| Field | Type | Description |
| --- | --- | --- |
| `email_sent` | boolean | Always `true` |
| `expires_in` | integer | Link lifetime in seconds (`1800`) |
| `reset_token` | string \| null | The token itself — **non-production only**; `null` in production |

> The response is **identical whether or not the address is registered**. Never branch on it.
> Issuing a new link invalidates any outstanding one, so a mailbox holding three reset emails
> has exactly one that works — the newest.

---

### `POST /api/v1/auth/reset-password`

Completes a reset. **Public.**

**Request body — `ResetPasswordRequest`**

| Field | Type | Required | Constraints |
| --- | --- | --- | --- |
| `token` | string | ✅ | ≥ 1 — from the link |
| `new_password` | string | ✅ | 8–128, all four character classes |

**`200` — `PasswordChangeResult`** → `{ "detail": "…", "sessions_revoked": 3 }`

**Errors** — `401 invalid_token` (never issued) · `401 revoked_token` (already used or expired) ·
`404 user_not_found` · `403 inactive_user` · `422 weak_password`

> **Every session is ended**, including the one that requested the reset. Send the user to sign in.

---

### `POST /api/v1/auth/verify-email/request`

Sends a verification link for the signed-in account. 🔒 **Auth required.** No request body.

**`200` — `EmailVerificationIssued`**

| Field | Type | Description |
| --- | --- | --- |
| `email_sent` | boolean | Whether a link was sent |
| `already_verified` | boolean | `true` when the address was already confirmed and nothing was sent |
| `expires_in` | integer | Link lifetime in seconds (`172800` = 48 h) |
| `verification_token` | string \| null | **Non-production only** |

---

### `POST /api/v1/auth/verify-email`

Confirms an address from the mailed token. **Public.**

**Request body — `VerifyEmailRequest`** → `{ "token": "…" }`

**`200` — `CurrentUserResponse`** with `is_verified: true`.

**Errors** — `401 invalid_token` (never issued, **or the address has changed since**) ·
`401 revoked_token` (already used or expired) · `404 user_not_found`

---

### `GET /api/v1/auth/sessions`

Lists live sessions — one per refresh token that has not been rotated, revoked or expired.
🔒 **Auth required.**

**`200` — `SessionResponse[]`**

| Field | Type | Description |
| --- | --- | --- |
| `id` | string (uuid) | Session identifier |
| `user_agent` | string \| null | Client that opened it |
| `created_at` | string (date-time) | When it was opened, UTC |
| `expires_at` | string (date-time) | When it expires, UTC |

> Newest first. A session the user does not recognise is a signal to change their password,
> which ends all of them.

---

### `POST /api/v1/auth/sessions/revoke-all`

Ends every session, **including the current one**. 🔒 **Auth required.** No request body.

**`200` — `PasswordChangeResult`** → `{ "detail": "Signed out everywhere.", "sessions_revoked": 4 }`

> Clear local tokens and route to sign-in immediately after this succeeds.

---

## Module · Users

`/api/v1/users` — 8 self-service endpoints. (Three further admin-only routes live under this
prefix and are documented under [Administration](#module--administration).)

| Method | Path | Auth | Summary |
| --- | --- | --- | --- |
| `GET` | `/users/me` | ✅ | Get my profile |
| `PATCH` | `/users/me` | ✅ | Update my profile |
| `DELETE` | `/users/me` | ✅ | Close my account |
| `GET` | `/users/me/account` | ✅ | Get my account information |
| `POST` | `/users/me/deactivate` | ✅ | Deactivate my account |
| `POST` | `/users/me/profile-picture` | ✅ | Upload my profile picture |
| `DELETE` | `/users/me/profile-picture` | ✅ | Remove my profile picture |
| `GET` | `/users/{user_id}` | ✅ | Get a public profile |

---

### `GET /api/v1/users/me`

The full profile of the signed-in account. 🔒 **Auth required.**

**`200` — `UserResponse`**

| Field | Type | Description |
| --- | --- | --- |
| `id` | string (uuid) | Account identifier |
| `email` · `username` | string | Identity |
| `full_name` · `first_name` · `last_name` | string \| null | Names |
| `display_name` | string | Best available name — structured name, else `full_name`, else the handle |
| `bio` | string \| null | Short self-description (≤ 500) |
| `profile_picture_url` | string \| null | Public URL, resolved from the stored key |
| `country` | string \| null | ISO 3166-1 alpha-2 |
| `city` | string \| null | City of residence |
| `timezone` | string | IANA name, default `UTC` |
| `language` | string | BCP 47 tag, default `en` |
| `theme` | `light` \| `dark` \| `system` | Colour scheme |
| `accent_color` | string | Accent palette |
| `is_active` · `is_verified` | boolean | Account state |
| `role` | UserRole | Authorisation role |
| `is_superuser` | boolean | Derived from `role` |
| `onboarding_completed` | boolean | First-run flow finished |
| `last_login` | string (date-time) \| null | UTC |
| `deleted_at` | string (date-time) \| null | Soft-deletion time when closed |
| `created_at` · `updated_at` | string (date-time) | UTC |

---

### `PATCH /api/v1/users/me`

Partial profile update. **Only the keys present are written.** 🔒 **Auth required.**

**Request body — `UpdateUserRequest`** (at least one field required)

| Field | Type | Constraints | Description |
| --- | --- | --- | --- |
| `first_name` · `last_name` | string \| null | ≤ 60 | Given / family name |
| `bio` | string \| null | ≤ 500 | Short self-description |
| `country` | string \| null | 2 chars | ISO 3166-1 alpha-2 |
| `city` | string \| null | ≤ 100 | City of residence |
| `timezone` | string \| null | Valid IANA name | Validated against the system tz database |
| `language` | string \| null | `^[a-z]{2}(-[a-z0-9]{2,8})?$` | BCP 47 tag |
| `username` | string \| null | 3–50, unique | New handle |
| `email` | string \| null | valid, unique | New address |

```bash
curl -X PATCH http://localhost:8000/api/v1/users/me \
  -H "Authorization: Bearer $ACCESS" -H 'Content-Type: application/json' \
  -d '{"first_name":"Mubashir","city":"Karachi","timezone":"Asia/Karachi"}'
```

**`200` — `UserResponse`** · **Errors** — `409 user_already_exists` · `422 validation_error`

> Sending an empty body is rejected. Changing `email` does **not** re-verify automatically —
> `is_verified` stays as it was and any outstanding verification link is invalidated; request a
> new one.
> **Theme, accent, language and timezone are also writable through `PATCH /api/v1/settings`**,
> which is the better place for them since it covers every preference in one call.

---

### `GET /api/v1/users/me/account`

Account status and preferences without the profile content. 🔒 **Auth required.**

**`200` — `AccountInfoResponse`** — `id`, `email`, `username`, `is_active`, `is_verified`,
`role`, `is_superuser`, `is_deleted`, `onboarding_completed`, `timezone`, `language`, `theme`,
`accent_color`, `has_profile_picture`, `last_login`, `created_at`, `updated_at`, `deleted_at`.

---

### `POST /api/v1/users/me/profile-picture`

Uploads and sets a profile picture. 🔒 **Auth required.** `multipart/form-data`.

| Part | Type | Required | Description |
| --- | --- | --- | --- |
| `file` | binary | ✅ | JPG, PNG or WEBP, ≤ 5 MB |

**`200` — `ProfileImageResponse`** → `profile_picture_url`, `content_type`, `size_bytes`,
`uploaded_at`.

**Errors** — `413 file_too_large` · `422 invalid_image`

> The format is read from the file's **bytes**, not the declared `Content-Type`. See
> [File uploads](#file-uploads).
> `POST /api/v1/upload/avatar` does the same thing and additionally raises a notification and an
> activity entry. Prefer it for new work.

---

### `DELETE /api/v1/users/me/profile-picture`

Removes the picture and deletes the stored file. 🔒 **Auth required.**
**`200` — `OperationResult`**

---

### `POST /api/v1/users/me/deactivate`

Deactivates the account without deleting anything. 🔒 **Auth required.**
**`200` — `OperationResult`**

> Reversible only by an administrator (`POST /api/v1/users/{user_id}/reactivate`). Every
> subsequent protected request returns `403 inactive_user`.

---

### `DELETE /api/v1/users/me`

Closes the account — a **soft delete**. 🔒 **Auth required.**

**Request body — `DeleteAccountRequest`**

| Field | Type | Required | Description |
| --- | --- | --- | --- |
| `password` | string | ✅ | Current password — a stolen access token alone cannot destroy an account |
| `confirm` | boolean | ✅ | Must be `true` |
| `reason` | string \| null | — | Optional feedback (≤ 500) |

**`200` — `OperationResult`** · **Errors** — `401 invalid_credentials` · `422` when `confirm` is not `true`

> The row is **not** removed: conversations, tickets and history stay intact and the audit trail
> survives. Tokens are invalidated. Clear local state and route to sign-in.

---

### `GET /api/v1/users/{user_id}`

Another user's public profile. 🔒 **Auth required.**

| Parameter | In | Type | Description |
| --- | --- | --- | --- |
| `user_id` | path | uuid | Account to read |

**`200` — `PublicUserResponse`** → `username`, `display_name`, `bio`, `profile_picture_url`,
`country`, `city`, `member_since`.

> Deliberately omits the email address, every flag, and all audit timestamps. A closed or
> deactivated account reports **404**, not 403.

---

## Module · Settings, onboarding & app config

5 endpoints. Note these sit at the **root** of `/api/v1`, not under `/users`.

| Method | Path | Auth | Summary |
| --- | --- | --- | --- |
| `GET` | `/settings` | ✅ | Get my settings |
| `PATCH` | `/settings` | ✅ | Update my settings |
| `GET` | `/onboarding` | ✅ | Get onboarding status |
| `POST` | `/onboarding/complete` | ✅ | Complete onboarding |
| `GET` | `/app/config` | — | Application configuration |

---

### `GET /api/v1/settings`

Every preference the account holds. 🔒 **Auth required.**

**`200` — `SettingsResponse`**

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `theme` | `light` \| `dark` \| `system` | `system` | Colour scheme |
| `accent_color` | string | `indigo` | One of `supported_accent_colors` from `/app/config` |
| `language` | string | `en` | BCP 47 tag |
| `timezone` | string | `UTC` | IANA name |
| `sidebar_collapsed` | boolean | `false` | Whether the sidebar starts collapsed |
| `animations_enabled` | boolean | `true` | Whether transitions are animated |
| `notifications_enabled` | boolean | `true` | Whether notifications are delivered |
| `sound_enabled` | boolean | `true` | Whether notifications play a sound |
| `image_quality` | `low` \| `standard` \| `high` | `standard` | Fidelity for generated images |
| `search_radius_meters` | integer | `5000` | Default nearby-search radius (100–50000) |
| `ai_model` | string \| null | `null` | Preferred chat model; `null` follows the deployment default |

> A user who has never opened the settings screen gets a **complete object of defaults**, not an
> empty one — you never have to handle a missing field.

---

### `PATCH /api/v1/settings`

Partial update. **Only the keys present are written**, so sending one toggle does not reset the
rest. 🔒 **Auth required.**

**Request body — `UpdateSettingsRequest`** — every field from `SettingsResponse`, all optional,
at least one required.

```bash
curl -X PATCH http://localhost:8000/api/v1/settings \
  -H "Authorization: Bearer $ACCESS" -H 'Content-Type: application/json' \
  -d '{"theme":"dark","accent_color":"violet","sidebar_collapsed":true}'
```

**`200`** — the **complete** `SettingsResponse`, not just what changed. `message` reports how
many settings were updated.

**Errors** — `422 validation_error`

An unsupported accent is rejected explicitly:

```json
{
  "field": "body.accent_color",
  "message": "Value error, unsupported accent colour; choose one of: indigo, violet, blue, cyan, emerald, amber, orange, rose, slate",
  "type": "value_error"
}
```

> **Changing `theme` or `accent_color` raises a notification and an activity entry** in the
> background. The other preferences do not.
> Because the response is the whole object, use it to replace your local settings store outright.

---

### `GET /api/v1/onboarding`

Whether the first-run flow still needs showing. 🔒 **Auth required.**

**`200` — `OnboardingStatus`**

| Field | Type | Description |
| --- | --- | --- |
| `completed` | boolean | Once `true`, never ask again |
| `steps` | `OnboardingStep[]` | `{ key, title, description }` — currently `profile`, `preferences`, `location`, `explore` |

---

### `POST /api/v1/onboarding/complete`

Marks the flow finished. **Idempotent.** 🔒 **Auth required.** No request body.
**`200` — `OnboardingStatus`** with `completed: true`.

---

### `GET /api/v1/app/config`

Everything a client needs at boot. **Public.**

**`200` — `AppConfigResponse`** (live values):

```json
{
  "success": true,
  "message": "Application configuration retrieved.",
  "data": {
    "app_name": "Queryly",
    "version": "1.0.0",
    "environment": "development",
    "api_prefix": "/api/v1",
    "max_upload_size_mb": 5.0,
    "supported_languages": ["en", "ur", "ar", "fr", "es"],
    "supported_themes": ["light", "dark", "system"],
    "supported_accent_colors": ["indigo","violet","blue","cyan","emerald","amber","orange","rose","slate"],
    "image_quality_options": ["low", "standard", "high"],
    "default_search_radius_meters": 5000,
    "min_search_radius_meters": 100,
    "max_search_radius_meters": 50000,
    "features": {
      "ai_chat": true,
      "web_search": true,
      "maps": true,
      "image_generation": true,
      "streaming": true
    }
  },
  "meta": { "request_id": "…" }
}
```

> **Fetch this once at boot and cache it.** Build theme pickers, accent swatches, language
> menus, upload validators and radius sliders from it rather than hard-coding lists that drift
> from the server. Hide features whose flag is `false` — `ai_chat` and `web_search` are `false`
> when no provider key is configured.
> The payload is an **allow-list**, hand-picked field by field, so a credential added to the
> settings object can never appear here.

---

## Module · AI Chat

`/api/v1/chat` — 19 endpoints. Conversations backed by Groq, with streaming, editing,
regeneration, search and usage accounting.

**Every route in this module is rate-limited at the AI allowance** (20/min, 300/hour).

| Method | Path | Auth | Summary |
| --- | --- | --- | --- |
| `POST` | `/chat` | ✅ | Send a message |
| `POST` | `/chat/stream` | ✅ | Send a message and stream the reply |
| `POST` | `/chat/conversations` | ✅ | Create a conversation |
| `GET` | `/chat/conversations` | ✅ | List my conversations |
| `DELETE` | `/chat/conversations` | ✅ | Delete all my conversations |
| `GET` | `/chat/conversations/statistics` | ✅ | My chat usage |
| `GET` | `/chat/conversations/{id}` | ✅ | Get a conversation |
| `PATCH` | `/chat/conversations/{id}` | ✅ | Rename a conversation |
| `DELETE` | `/chat/conversations/{id}` | ✅ | Delete a conversation |
| `POST` | `/chat/conversations/{id}/archive` | ✅ | Archive a conversation |
| `POST` | `/chat/conversations/{id}/restore` | ✅ | Restore an archived conversation |
| `POST` | `/chat/conversations/{id}/pin` | ✅ | Pin a conversation |
| `POST` | `/chat/conversations/{id}/unpin` | ✅ | Unpin a conversation |
| `PUT` | `/chat/conversations/{id}/pin` | ✅ | Set the pinned state from a body |
| `GET` | `/chat/messages/{conversation_id}` | ✅ | Read a transcript |
| `PATCH` | `/chat/messages/{message_id}` | ✅ | Edit a message and re-answer |
| `POST` | `/chat/messages/{conversation_id}/regenerate` | ✅ | Regenerate the last reply |
| `GET` | `/chat/search` | ✅ | Search my chats |
| `GET` | `/chat/usage` | ✅ | My model usage |

### Core objects

**`MessageResponse`**

| Field | Type | Description |
| --- | --- | --- |
| `id` | string (uuid) | Message identifier |
| `conversation_id` | string (uuid) | Thread it belongs to |
| `role` | `system` \| `user` \| `assistant` \| `tool` | Author |
| `content` | string | Body, **as Markdown** |
| `token_count` | integer | Tokens attributed to this message |
| `model` | string \| null | Model that produced it; `null` on a user message |
| `latency_ms` | integer \| null | How long the provider took |
| `attachments` | `AttachmentMetadata[]` | Files carried by the message |
| `metadata` | object | Structured context about the turn |
| `edited` | boolean | Whether the body has changed since it was written |
| `edited_at` | string (date-time) \| null | When it was last edited |
| `previous_versions` | `MessageRevision[]` | Superseded bodies, oldest first — `{ content, replaced_at }` |
| `superseded_by_id` | string (uuid) \| null | The reply that replaced this one when it was regenerated |
| `created_at` · `updated_at` | string (date-time) | UTC |

**`ConversationResponse`**

| Field | Type | Description |
| --- | --- | --- |
| `id` · `user_id` | string (uuid) | Identifiers |
| `title` | string | Human-readable title |
| `model` | string \| null | Model used most recently |
| `message_count` | integer | Stored messages |
| `usage` | `TokenUsageResponse` | Cumulative `{ prompt_tokens, completion_tokens, total_tokens, estimated }` |
| `last_message_at` | string (date-time) \| null | Orders the sidebar |
| `is_pinned` · `is_archived` | boolean | Sidebar state |
| `archived_at` | string (date-time) \| null | When archived |
| `created_at` · `updated_at` | string (date-time) | UTC |

---

### `POST /api/v1/chat`

Sends a message and waits for the complete reply. 🔒 **Auth required.**

**Request body — `ChatRequest`**

| Field | Type | Required | Constraints | Description |
| --- | --- | --- | --- | --- |
| `message` | string | ✅ | ≥ 1 char, ≤ 8000 | The user's message |
| `conversation_id` | string (uuid) \| null | — | | Continue a thread; omit to start a new one |
| `model` | string \| null | — | ≤ 100 | Model override |
| `temperature` | number \| null | — | 0.0–2.0 | Sampling temperature |
| `max_tokens` | integer \| null | — | 1–32768 | Completion length cap |
| `title` | string \| null | — | 1–255 | Title for a new thread; derived from the message when omitted |

```bash
curl -X POST http://localhost:8000/api/v1/chat \
  -H "Authorization: Bearer $ACCESS" -H 'Content-Type: application/json' \
  -d '{"message": "Explain database indexes in two sentences."}'
```

**`200` — `ChatResponse`**

```json
{
  "success": true,
  "message": "Reply generated.",
  "data": {
    "conversation_id": "32f345fc-fcba-4841-b960-8af690f67860",
    "title": "Explain database indexes",
    "message": {
      "id": "1640a991-d21d-4167-8d35-38d8d9ba8fab",
      "conversation_id": "32f345fc-fcba-4841-b960-8af690f67860",
      "role": "assistant",
      "content": "An index is a lookup structure…",
      "token_count": 128,
      "model": "llama-3.3-70b-versatile",
      "latency_ms": 294,
      "attachments": [],
      "metadata": {},
      "edited": false,
      "edited_at": null,
      "previous_versions": [],
      "superseded_by_id": null,
      "created_at": "2026-08-05T20:14:22Z",
      "updated_at": "2026-08-05T20:14:22Z"
    },
    "user_message": { "…": "the stored user message" },
    "model": "llama-3.3-70b-versatile",
    "usage": { "prompt_tokens": 133, "completion_tokens": 6, "total_tokens": 139, "estimated": false },
    "finish_reason": "stop",
    "latency_ms": 294.48,
    "created": true
  },
  "meta": { "request_id": "…" }
}
```

**Errors** — `404 conversation_not_found` · `409 duplicate_request` · `429 ai_rate_limited` ·
`502 ai_provider_error` · `503 ai_unavailable` · `504 ai_timeout`

> `created: true` means this request opened a new thread — insert it into your sidebar.
> `usage.estimated: true` means the provider reported no usage and it was approximated.
> Both messages are persisted **before** the response returns.

---

### `POST /api/v1/chat/stream`

Same as `POST /chat`, but the reply arrives token by token as **server-sent events**. 🔒 **Auth
required.** Returns `text/event-stream`, **not** the JSON envelope. See
[Streaming (SSE)](#streaming-sse) for the full protocol and a verified trace.

---

### `POST /api/v1/chat/conversations`

Opens an **empty** conversation. 🔒 **Auth required.** → `201 Created`

**Request body — `CreateConversationRequest`** (optional) → `{ "title": "Apartment search" }`

**`201` — `ConversationResponse`**

> Most clients do not need this: sending a message without a `conversation_id` creates and
> titles a thread in one round trip. Use this when the thread must exist before the user has
> typed — a new-chat screen that needs somewhere to attach a file. An empty conversation is
> swept away by the retention job if nothing is ever said in it.

---

### `GET /api/v1/chat/conversations`

A page of the signed-in user's conversations. 🔒 **Auth required.**

| Parameter | In | Type | Default | Description |
| --- | --- | --- | --- | --- |
| `q` | query | string | — | Free-text title search (≤ 200) |
| `archived` | query | boolean | — | Only archived, or only unarchived |
| `pinned` | query | boolean | — | Only pinned, or only unpinned |
| `page` · `page_size` · `sort_by` · `sort_order` | query | | | Standard pagination |

`sort_by` accepts `created_at`, `updated_at`, `title`, `last_message_at`.

**`200` — `ConversationResponse[]`** with `meta.pagination`.

> Default order is **pinned first, then most recent activity** — the sidebar order. Only
> override it with `sort_by` if the user explicitly asks.

---

### `GET /api/v1/chat/conversations/{conversation_id}`

One conversation with a page of its transcript. 🔒 **Auth required.**

**`200` — `ConversationDetailResponse`** — every `ConversationResponse` field plus
`messages: MessageResponse[]` in chronological order.

**Errors** — `404 conversation_not_found`

---

### `PATCH /api/v1/chat/conversations/{conversation_id}`

Renames a conversation. 🔒 **Auth required.**

**Request body — `RenameConversationRequest`** → `{ "title": "Database indexing notes" }`
(1–255, not blank)

**`200` — `ConversationResponse`**

---

### `POST .../archive` · `POST .../restore`

Archive hides a thread from the default listing; restore brings it back. 🔒 **Auth required.**
No request body. **`200` — `ConversationResponse`**

> **Archiving a thread also unpins it.**

---

### `POST .../pin` · `POST .../unpin` · `PUT .../pin`

Pinned threads sort above everything else whatever their last activity. 🔒 **Auth required.**

- `POST .../pin` and `POST .../unpin` take **no body** — usually easier to call.
- `PUT .../pin` takes `ConversationStateRequest` → `{ "pinned": true }`.

All three return **`200` — `ConversationResponse`**.

---

### `DELETE /api/v1/chat/conversations/{conversation_id}`

Deletes a conversation and, by cascade, every message in it. 🔒 **Auth required.**
**`200` — `DeletionResult`** → `{ "deleted": 1 }`

> Irreversible. Confirm first. The **usage ledger survives** — deleting a thread does not
> rewrite what the platform was billed for.

---

### `DELETE /api/v1/chat/conversations`

Deletes **every** conversation the user owns. 🔒 **Auth required.**
**`200` — `DeletionResult`** → `{ "deleted": 12 }`

> Destructive and irreversible. Require typed confirmation.

---

### `GET /api/v1/chat/conversations/statistics`

Aggregate chat usage. 🔒 **Auth required.**

**`200` — `ConversationStats`** → `conversations`, `messages`, `total_tokens`, `by_role`
(message count per role), `archived`, `pinned`.

---

### `GET /api/v1/chat/messages/{conversation_id}`

A page of one conversation's transcript, **oldest first** — a transcript reads top to bottom,
which is the opposite of the newest-first default elsewhere. 🔒 **Auth required.**

**`200` — `MessageResponse[]`** with `meta.pagination`. **Errors** — `404 conversation_not_found`

> **Rendering revisions.** A message carrying `superseded_by_id` is an **older generation**. To
> show only the current thread, skip them. To offer "show other attempts", group by
> `superseded_by_id` and let the user step back through them. A message with `edited: true`
> carries its earlier bodies in `previous_versions`.

---

### `PATCH /api/v1/chat/messages/{message_id}`

Rewrites one of the user's **own** messages and produces a new reply to it. 🔒 **Auth required.**

**Request body — `EditMessageRequest`**

| Field | Type | Required | Constraints |
| --- | --- | --- | --- |
| `content` | string | ✅ | ≥ 1 char — the new body |
| `model` | string \| null | — | Model override for the new reply |
| `temperature` | number \| null | — | 0.0–2.0 |
| `max_tokens` | integer \| null | — | 1–32768 |

**`200` — `ChatResponse`** (same shape as `POST /chat`, with `created: false`)

**Errors** — `400 bad_request` (**the message is an assistant reply — regenerate instead**) ·
`404 not_found` (missing or owned by someone else) · AI errors as for `POST /chat`

> **Nothing is deleted.** The original body is kept in the message's `previous_versions`, and
> every assistant reply that followed is marked with `superseded_by_id` pointing at the new one
> — those replies answered a question that was never asked in that form.
> The prompt is rebuilt from the thread **up to and including** the edited message, so a
> superseded reply never conditions its own replacement.

---

### `POST /api/v1/chat/messages/{conversation_id}/regenerate`

Answers the most recent question again. 🔒 **Auth required.**

**Request body — `RegenerateRequest`** (optional) — `model`, `temperature`, `max_tokens`.

**`200` — `ChatResponse`**

**Errors** — `404 conversation_not_found` · `409 conflict` (**no assistant reply to regenerate
yet**) · AI errors

> The previous reply is **kept**, marked with `superseded_by_id` pointing at the replacement —
> which is usually why a user regenerates. **Raise `temperature`** (e.g. `1.2`) to get a
> genuinely different answer: at zero the model will mostly repeat itself.

---

### `GET /api/v1/chat/search`

Searches the signed-in user's messages. 🔒 **Auth required.**

| Parameter | In | Type | Required | Description |
| --- | --- | --- | --- | --- |
| `q` | query | string | ✅ | Free-text term (1–200) |
| `conversation_id` | query | uuid | — | Restrict to one thread |
| `role` | query | MessageRole | — | Restrict to one author |
| `page` · `page_size` | query | | — | Standard pagination |

**`200` — `MessageSearchHit[]`** with `meta.pagination`:

| Field | Type | Description |
| --- | --- | --- |
| `message` | `MessageResponse` | The matching message |
| `conversation_id` | string (uuid) | Thread it belongs to |
| `conversation_title` | string | Title of that thread |

> Matching is case-insensitive and partial, over message bodies **and conversation titles** —
> someone searching `apartment` expects the thread they named "Apartment search" whether or not
> the word appears in a message. Each hit carries its conversation, so a result list needs no
> lookup per row. Newest first.

---

### `GET /api/v1/chat/usage`

What the signed-in user has consumed. 🔒 **Auth required.**

| Parameter | In | Type | Constraints | Description |
| --- | --- | --- | --- | --- |
| `days` | query | integer | 1–365 | Restrict to the last N days |

**`200` — `UsageSummaryResponse`**

```json
{
  "prompt_tokens": 133,
  "completion_tokens": 6,
  "total_tokens": 139,
  "requests": 1,
  "estimated_cost": 0.000083,
  "by_model": { "llama-3.3-70b-versatile": 139 }
}
```

| Field | Type | Description |
| --- | --- | --- |
| `prompt_tokens` · `completion_tokens` · `total_tokens` | integer | Token totals |
| `requests` | integer | Completions run |
| `estimated_cost` | number | **Estimated** cost in USD |
| `by_model` | object | Total tokens per model, heaviest first |

> **`estimated_cost` is an estimate and must be labelled as one in your UI.** It is computed
> from configured per-million-token rates, which change without notice; the provider's own
> invoice is the only authority. Values are small — format with enough decimal places
> (6+) or you will render `$0.00` for real usage.

---

## Module · Web Search

`/api/v1/search` — 6 endpoints. **AI rate limit applies.**

The assistant **decides for itself** whether a question needs the live web. A user never picks
between "chat" and "search" — send everything to `/chat` or `/search` and the backend routes it.

| Method | Path | Auth | Summary |
| --- | --- | --- | --- |
| `POST` | `/search` | ✅ | Ask a question, searched only if needed |
| `POST` | `/search/stream` | ✅ | Ask a question and stream the answer |
| `GET` | `/search/history` | ✅ | List my searches |
| `GET` | `/search/history/statistics` | ✅ | My search statistics |
| `DELETE` | `/search/history/{entry_id}` | ✅ | Delete one search |
| `DELETE` | `/search/history` | ✅ | Clear my search history |

---

### `POST /api/v1/search`

Answers a question, consulting the web and/or nearby places only when the message needs it.
🔒 **Auth required.**

**Request body — `SearchRequest`**

| Field | Type | Required | Constraints | Description |
| --- | --- | --- | --- | --- |
| `message` | string | ✅ | 1–500 | The user's message |
| `conversation_id` | string (uuid) \| null | — | | Continue a thread |
| `force_search` | boolean | — | default `false` | Search without asking the classifier |
| `search_enabled` | boolean | — | default `true` | Set `false` to answer without ever searching |
| `places_enabled` | boolean | — | default `true` | Set `false` to never look for nearby places |
| `latitude` · `longitude` | number \| null | — | ±90 / ±180 | Where the user is, for nearby questions |
| `category` | `SearchType` \| null | — | | Force a topical category |
| `max_results` | integer \| null | — | | Sources to retrieve |
| `model` | string \| null | — | | Model override |

```bash
curl -X POST http://localhost:8000/api/v1/search \
  -H "Authorization: Bearer $ACCESS" -H 'Content-Type: application/json' \
  -d '{"message": "Latest AI news this week"}'
```

**`200` — `SearchResponse`**

| Field | Type | Description |
| --- | --- | --- |
| `conversation_id` · `title` | string | Thread the exchange belongs to |
| `answer` | string | The answer, with a `Sources:` list when searched |
| `message` · `user_message` | `MessageResponse` | The stored messages |
| `decision` | `SearchDecision` | **Why** the web was or was not consulted |
| `results` | `SearchResult[]` | Ranked sources the answer drew on |
| `provider` | string \| null | Search provider that supplied them |
| `cached` | boolean | Whether the sources came from the cache |
| `search_duration_ms` | number | Time spent searching |
| `model` · `usage` · `latency_ms` · `created` | | As for chat |
| `place_intent` | `PlaceIntent` \| null | Whether the message asked for somewhere to go |
| `places` | `BusinessResult[]` | Nearby places the answer drew on |
| `center` | `Coordinates` \| null | Point the nearby search was centred on |
| `location_required` | boolean | **`true` when the message needs a location and none is known** |

**`SearchDecision`** — `needs_search`, `category`, `query`, `reason`, `confidence` (0–1),
`decided_by` (`rule` \| `model` \| `caller`).

**`SearchResult`** — `title`, `url`, `domain`, `snippet`, `published_at`, `relevance`,
`freshness`, `authority`, `rank_score` (all 0–1), `provider`.

> **Handle `location_required`.** When it is `true` the message needed a nearby place but no
> coordinates were known. Prompt for permission, then **retry the same message with `latitude`
> and `longitude`**. Do not show the answer as final.
> `decision.reason` is human-readable — surfacing it ("Searched because: asks for current
> information") makes the assistant's behaviour legible.

---

### `POST /api/v1/search/stream`

The same pipeline, streamed. Emits **`decision` and `sources` events before generation starts**,
so you can show "Searching…" and render source cards while the answer is still being written.
See [Streaming (SSE)](#streaming-sse).

---

### `GET /api/v1/search/history`

A page of recorded searches. 🔒 **Auth required.**

| Parameter | In | Type | Description |
| --- | --- | --- | --- |
| `q` | query | string | Free-text term |
| `search_type` | query | `SearchType` | Restrict to one category |
| `page` · `page_size` · `sort_by` · `sort_order` | query | | Standard pagination |

**`200` — `SearchHistoryResponse[]`** → `id`, `user_id`, `conversation_id`, `query`,
`search_type`, `provider`, `result_count`, `duration_ms`, `cached`, `created_at`.

---

### `GET /api/v1/search/history/statistics`

Aggregate search activity. 🔒 **Auth required.**

### `DELETE /api/v1/search/history/{entry_id}`

Removes one entry. 🔒 **Auth required.** **Errors** — `404 not_found`

### `DELETE /api/v1/search/history`

Clears the whole history. 🔒 **Auth required.**

---

## Module · Maps & Places

`/api/v1/location` — 10 endpoints, over OpenStreetMap. **AI rate limit applies.**

| Method | Path | Auth | Summary |
| --- | --- | --- | --- |
| `POST` | `/location/geocode` | ✅ | Resolve an address into coordinates |
| `POST` | `/location/reverse-geocode` | ✅ | Resolve coordinates into an address |
| `POST` | `/location/search` | ✅ | Search for a place by name |
| `POST` | `/location/nearby` | ✅ | Find businesses near a point |
| `GET` | `/location/me` | ✅ | Get my stored location |
| `DELETE` | `/location/me` | ✅ | Forget my stored location |
| `GET` | `/location/history` | ✅ | List my location searches |
| `GET` | `/location/history/statistics` | ✅ | My location statistics |
| `DELETE` | `/location/history/{entry_id}` | ✅ | Delete one location search |
| `DELETE` | `/location/history` | ✅ | Clear my location history |

---

### `POST /api/v1/location/nearby`

Finds businesses around a point. 🔒 **Auth required.**

**Request body — `NearbySearchRequest`**

| Field | Type | Required | Constraints | Description |
| --- | --- | --- | --- | --- |
| `category` | `PlaceCategory` \| null | — | | Kind of place to look for |
| `keyword` | string \| null | — | | Free text matched against names; a category is inferred from it |
| `latitude` · `longitude` | number \| null | — | ±90 / ±180 | Centre of the search |
| `address` | string \| null | — | | Address to geocode and search around |
| `radius_meters` | integer | — | 50–50000, default `3000` | How far to search |
| `limit` | integer | — | 1–100, default `20` | Maximum places |
| `open_now` | boolean | — | default `false` | Keep only places whose hours say they are open |
| `sort_by` | `relevance` \| `distance` \| `rating` \| `name` | — | default `relevance` | Ordering |
| `save_location` | boolean | — | default `true` | Remember these coordinates for later requests |

Supply **either** coordinates **or** an `address`. With neither, the user's stored location is used.

```bash
curl -X POST http://localhost:8000/api/v1/location/nearby \
  -H "Authorization: Bearer $ACCESS" -H 'Content-Type: application/json' \
  -d '{"category":"pharmacy","latitude":33.7078,"longitude":73.0563,"radius_meters":2000}'
```

**`200` — `NearbyResponse`** → `category`, `center`, `radius_meters`, `location`, `results`,
`total`, `provider`, `cached`, `duration_ms`.

**`BusinessResult`**

| Field | Type | Description |
| --- | --- | --- |
| `name` | string | Name of the place |
| `category` | `PlaceCategory` | Category it was matched under |
| `osm_type` · `osm_id` | string · integer | OpenStreetMap element |
| `latitude` · `longitude` | number | Coordinates |
| `address` · `city` | string \| null | When tagged |
| `distance_meters` | number | Distance from the search centre |
| `osm_url` | string | Link to the place on OpenStreetMap |
| `phone` · `website` | string \| null | When tagged |
| `opening_hours` | object \| null | `{ raw, open_now }` |
| `rating` | number \| null | When the data carries one |
| `completeness` · `popularity` · `rank_score` | number | Ranking signals, 0–1 |
| `tags` | object | Remaining OpenStreetMap tags |

**Errors** — `404 no_places_found` · `422 location_required` · `502 places_error` ·
`503 maps_unavailable` · `504 places_timeout`

> Data comes from **OpenStreetMap**, which is community-maintained: `phone`, `website`,
> `opening_hours` and `rating` are frequently `null`. Design for their absence.
> `rank_score` blends distance, completeness and popularity — the default ordering.
> `osm_url` is a ready-made "view on map" link.

---

### `POST /api/v1/location/geocode`

**Request body — `GeocodeRequest`** — `address` (2–500, required), `country_code` (bias),
`limit` (1–10, default 1).
**`200` — `LocationResponse[]`**

### `POST /api/v1/location/reverse-geocode`

**Request body — `ReverseGeocodeRequest`** — `latitude` (±90, required), `longitude` (±180, required).
**`200` — `LocationResponse`**

### `POST /api/v1/location/search`

**Request body — `PlaceSearchRequest`** — `query` (2–500, required), `latitude`, `longitude`
(bias), `country_code`, `limit` (1–20, default 5).
**`200` — `LocationResponse[]`**

**`LocationResponse`** — `display_name`, `latitude`, `longitude`, `address`, `city`, `state`,
`country`, `country_code`, `postal_code`, `place_type`, `osm_url`, `provider`, `cached`.

### `GET` / `DELETE /api/v1/location/me`

**`UserLocation`** → `latitude`, `longitude`, `updated_at`, `city`, `country`.

### Location history

`GET /location/history` (paginated), `GET /location/history/statistics`,
`DELETE /location/history/{entry_id}`, `DELETE /location/history`.

> Nominatim and Overpass are **free, rate-limited community infrastructure**. Responses are
> cached server-side. Debounce typeahead geocoding aggressively — at least 500 ms.

---

## Module · Properties

`/api/v1/properties` — 5 endpoints. **Public** — a visitor can browse before signing up.

| Method | Path | Auth | Summary |
| --- | --- | --- | --- |
| `GET` | `/properties` | — | Browse properties |
| `GET` | `/properties/facets` | — | Filter options |
| `POST` | `/properties/search` | — | Search properties |
| `POST` | `/properties/recommend` | — | Recommend properties |
| `GET` | `/properties/{property_id}` | — | Get a property |

---

### `GET /api/v1/properties`

The catalogue, newest first.

| Parameter | In | Type | Default | Description |
| --- | --- | --- | --- | --- |
| `q` | query | string | — | Free-text term (≤ 200) |
| `city` | query | string | — | City, matched case-insensitively |
| `area` | query | string | — | Neighbourhood, matched as a **prefix** — `DHA` finds `DHA Phase 5` |
| `property_type` | query | `PropertyType[]` | — | Repeatable |
| `listing_type` | query | `sale` \| `rent` | — | |
| `status` | query | `PropertyStatus` | `available` | Send explicitly to widen |
| `min_price` · `max_price` | query | number | — | Price bounds |
| `min_bedrooms` · `max_bedrooms` | query | integer | — | Bedroom bounds |
| `page` · `page_size` · `sort_by` · `sort_order` | query | | | Standard pagination |

`sort_by` accepts `created_at`, `price`, `area_sqft`, `bedrooms`, `city`.

**`200` — `PropertySummary[]`** with `meta.pagination`:

```json
{
  "id": "6f1a2b3c-…",
  "title": "3 Bedroom Apartment in F-11",
  "city": "Islamabad",
  "area": "F-11",
  "property_type": "apartment",
  "listing_type": "sale",
  "status": "available",
  "price": "42500000.00",
  "currency": "PKR",
  "bedrooms": 3,
  "bathrooms": 2,
  "area_sqft": 1850,
  "thumbnail": "https://…"
}
```

> **`price` is a decimal *string*, never a float** — it is quoted to a customer and would be
> reconciled against a payment processor. Parse it with a decimal library, not `parseFloat`.
> `bedrooms` and `bathrooms` are `null` on plots, offices and shops: an empty plot has no
> bedrooms, which is different from having zero.

---

### `POST /api/v1/properties/search`

The same search, taking criteria in a body — use it when the filter set is too large for a query
string.

**Request body — `PropertyFilters`** — `query`, `city`, `area`, `property_types[]`,
`listing_type`, `status` (default `available`, send `null` for every state), `min_price`,
`max_price`, `min_bedrooms`, `max_bedrooms`, `min_bathrooms`, `min_area_sqft`, `max_area_sqft`.

**`200` — `PropertySummary[]`** with `meta.pagination`.

**Errors** — `422 validation_error` for an **inverted range**:

```json
{ "field": "body", "message": "Value error, min_price cannot exceed max_price", "type": "value_error" }
```

> An inverted range is rejected rather than silently returning nothing — an empty result reads
> as "no such property" when it is really a bug in the caller.

---

### `POST /api/v1/properties/recommend`

Ranks the catalogue against what a customer wants and returns the best matches **with reasons**.

**Request body — `RecommendationRequest`** (at least one preference required)

| Field | Type | Constraints | Description |
| --- | --- | --- | --- |
| `message` | string \| null | ≤ 1000 | **Free text** — preferences are read out of it |
| `city` | string \| null | | Preferred city |
| `areas` | string[] \| null | | Preferred neighbourhoods |
| `budget` | number \| string \| null | > 0 | What they can spend |
| `listing_type` | `sale` \| `rent` \| null | | Buying or renting |
| `property_types` | `PropertyType[]` \| null | | Kinds of interest |
| `bedrooms` · `bathrooms` | integer \| null | 0–50 | Rooms wanted |
| `limit` | integer | 1–25, default `5` | Recommendations to return |

```bash
curl -X POST http://localhost:8000/api/v1/properties/recommend \
  -H 'Content-Type: application/json' \
  -d '{"message": "I need a 3 bedroom apartment in Islamabad, budget around 4 crore"}'
```

**`200` — `PropertyRecommendation[]`**

```json
[
  {
    "property": { "id": "…", "title": "Modern 3 Bed Flat, F-7", "price": "47300000.00", "…": "…" },
    "score": 0.834,
    "reasons": [
      "In Islamabad",
      "Has the 3 bedrooms you wanted",
      "Mentions bedroom, apartment, islamabad",
      "Matches the apartment you asked for"
    ]
  }
]
```

> **Constraints are scored, not filtered.** A customer saying "around 15 million" means
> approximately, and a hard filter drops the 15.4M flat that is exactly what they meant. A
> listing slightly over budget still appears, ranked lower. `score` runs 0–1; `reasons` are
> written in plain language — **render them**, they explain the ranking.
> `message` understands local money units — *lac*, *crore*, *k*, *million*. `2.5 crore` parses
> as 25,000,000. Explicit fields win over anything read from the text.
> With no `listing_type`, the **budget infers one**: under PKR 1,000,000 is read as a monthly
> rent, above it as a purchase — a sale price and a rent are different units and ranking both
> against one budget is meaningless.

---

### `GET /api/v1/properties/facets`

The values the catalogue can actually be filtered by.

| Parameter | In | Type | Description |
| --- | --- | --- | --- |
| `city` | query | string | Narrow the area list to one city |

**`200` — `PropertyFacets`** → `cities`, `areas`, `property_types`, `listing_types`,
`min_price`, `max_price`, `counts_by_city`.

> **Build your filter controls from this**, not from a hard-coded list that drifts.

---

### `GET /api/v1/properties/{property_id}`

One listing in full.

**`200` — `PropertyResponse`** — every `PropertySummary` field plus `description`, `address`,
`parking_spaces`, `furnished`, `amenities`, `latitude`, `longitude`, `gallery`,
`nearby_landmarks`, `owner_name`, `owner_phone`, `created_at`, `updated_at`.

`amenities` is an **open map of flags** — keys seen in the catalogue include `gas`,
`electricity`, `water`, `internet`, `security`, `lift`, `balcony`, `lawn`, `servant_quarter`,
`central_ac`, `swimming_pool`, `generator`, `mezzanine`, `possession`. Treat unknown keys
gracefully.

**Errors** — `404 property_not_found`

---

## Module · Property Visits

`/api/v1/visits` — 5 endpoints. All require authentication.

| Method | Path | Auth | Summary |
| --- | --- | --- | --- |
| `POST` | `/visits` | ✅ | Book a visit |
| `GET` | `/visits` | ✅ | List my visits |
| `GET` | `/visits/{visit_id}` | ✅ | Get a visit |
| `PATCH` | `/visits/{visit_id}` | ✅ | Reschedule a visit |
| `DELETE` | `/visits/{visit_id}` | ✅ | Cancel a visit |

---

### `POST /api/v1/visits`

Books a viewing. 🔒 **Auth required.** → `201 Created`

**Request body — `VisitCreate`**

| Field | Type | Required | Description |
| --- | --- | --- | --- |
| `property_id` | string (uuid) | ✅ | Property to view |
| `visit_date` | string (date) | ✅ | `YYYY-MM-DD`, local |
| `visit_time` | string (time) | ✅ | `HH:MM`, local |
| `notes` | string \| null | — | Anything to pass on (≤ 5000) |

**Rules enforced**

| Rule | Failure |
| --- | --- |
| Property must still be available | `409 property_unavailable` |
| Slot between **10:00 and 18:00**, any day | `422 invalid_visit_slot` |
| At least **2 hours' notice** | `422 invalid_visit_slot` |
| No more than **90 days** ahead | `422 invalid_visit_slot` |
| **One open viewing per property per customer** | `409 visit_already_booked` |

The duplicate-booking conflict carries the existing booking:

```json
{ "code": "visit_already_booked", "message": "You already have a visit booked for this property. Reschedule it instead of booking a second one.",
  "details": { "visit_id": "9a8b7c6d-…" } }
```

**`201` — `VisitResponse`** → `id`, `property_id`, `property` (a `PropertySummary`),
`visit_date`, `visit_time`, `status`, `notes`, `cancellation_reason`, `cancelled_at`,
`created_at`, `updated_at`.

**Errors** — `404 property_not_found` · plus the table above

> Read the bookable window from `GET /api/v1/company` → `visit_hours` rather than hard-coding
> 10:00–18:00. On `visit_already_booked`, offer "reschedule the existing one" using the
> `visit_id` in the details. Booking raises a notification and an activity entry.

---

### `GET /api/v1/visits`

A page of the user's viewings, **soonest first**. 🔒 **Auth required.**

| Parameter | In | Type | Description |
| --- | --- | --- | --- |
| `status` | query | `VisitStatus` | Restrict to one lifecycle state |
| `upcoming` | query | boolean | Only viewings still ahead |
| `page` · `page_size` · `sort_by` · `sort_order` | query | | Standard pagination |

**`200` — `VisitResponse[]`** — each carries a `property` summary, so no lookup per row.

---

### `GET /api/v1/visits/{visit_id}` · `PATCH` · `DELETE`

- **`GET`** — one viewing with its property. `404 visit_not_found`.
- **`PATCH`** — `VisitUpdate` → `visit_date`, `visit_time` (both required), `notes`. The new
  slot is validated exactly as a new booking. A viewing already completed or cancelled is
  rejected with `422 invalid_visit_slot`.
- **`DELETE`** — `VisitCancel` → `{ "reason": "…" }` (optional body). Free of charge, any time.

All three return **`200` — `VisitResponse`**.

> Cancelling **keeps** the viewing with `status: "cancelled"` rather than deleting it, so the
> history stays honest. Cancelling an already-cancelled viewing succeeds without overwriting the
> original reason.

---

## Module · Customer Support

`/api/v1/support` — 11 endpoints. Tickets, complaints, refunds, escalation and the FAQ library.

| Method | Path | Auth | Summary |
| --- | --- | --- | --- |
| `GET` | `/support/faqs` | — | List answered questions |
| `GET` | `/support/faqs/categories` | — | List FAQ categories |
| `POST` | `/support/tickets` | ✅ | Raise a support ticket |
| `GET` | `/support/tickets` | ✅ | List my tickets |
| `GET` | `/support/tickets/{ticket_id}` | ✅ | Get a ticket |
| `POST` | `/support/complaints` | ✅ | Submit a complaint |
| `GET` | `/support/complaints` | ✅ | List my complaints |
| `POST` | `/support/refunds` | ✅ | Request a refund |
| `GET` | `/support/refunds` | ✅ | List my refund requests |
| `GET` | `/support/refunds/summary` | ✅ | My refund position |
| `POST` | `/support/escalate` | ✅ | Escalate to a human agent |

> **A ticket is the spine.** A complaint or a refund request always *attaches* to one, so however
> a conversation starts there is a single reference number a customer can quote.

---

### `GET /api/v1/support/faqs`

The answered-questions library. **Public.**

| Parameter | In | Type | Description |
| --- | --- | --- | --- |
| `q` | query | string | Free-text term (≤ 200) — searches questions, keywords **and** bodies, best match first |
| `category` | query | string | Restrict to one category |
| `limit` | query | integer | 1–100 |

**`200` — `FaqResponse[]`** → `id` (stable, deep-linkable), `category`, `question`,
`answer` (**Markdown** — may contain headings, lists and tables).

> These are the **same answers the AI assistant quotes**, so a help centre built on this
> endpoint can never contradict the assistant. Render the answer with a Markdown component.

### `GET /api/v1/support/faqs/categories`

**Public.** **`200` — `string[]`** → currently `["Renting","Buying","Documents","Company","Payments","Visits"]`

---

### `POST /api/v1/support/tickets`

Opens a ticket. 🔒 **Auth required.** → `201 Created`

**Request body — `TicketCreate`**

| Field | Type | Required | Constraints |
| --- | --- | --- | --- |
| `category` | `TicketCategory` | ✅ | `booking_issue` \| `payment_issue` \| `property_issue` \| `refund` \| `complaint` \| `technical_issue` \| `other` |
| `subject` | string | ✅ | 3–255 |
| `description` | string | ✅ | 10–5000 |
| `priority` | `TicketPriority` \| null | — | Omit to derive from the category |

**`201` — `TicketResponse`**

```json
{
  "id": "…",
  "ticket_number": "QRY-7A9EE4",
  "category": "payment_issue",
  "priority": "high",
  "status": "open",
  "subject": "Token payment not showing against my booking",
  "description": "…",
  "assigned_to": null,
  "escalated": false,
  "resolved_at": null,
  "created_at": "…",
  "updated_at": "…"
}
```

> **`ticket_number` is what the customer quotes** — short and readable over a phone line, unlike
> the UUID. Show it prominently.
> Omitting `priority` raises **payment and refund** tickets at `high` automatically: a customer
> should not have to know to escalate something that is costing them money.
> Raising a ticket fires a notification and an activity entry in the background.

---

### `GET /api/v1/support/tickets`

| Parameter | In | Type | Description |
| --- | --- | --- | --- |
| `status` | query | `TicketStatus` | `open` \| `pending` \| `resolved` \| `closed` |
| `category` | query | `TicketCategory` | Subject area |
| `q` | query | string | Matches reference, subject and body |
| `page` · `page_size` · `sort_by` · `sort_order` | query | | Standard pagination |

**`200` — `TicketResponse[]`**, newest first.

### `GET /api/v1/support/tickets/{ticket_id}`

**`200` — `TicketResponse`** · **Errors** — `404 ticket_not_found`

---

### `POST /api/v1/support/complaints`

Records a complaint **and raises a ticket to track it**. 🔒 **Auth required.** → `201 Created`

**Request body — `ComplaintCreate`**

| Field | Type | Required | Constraints |
| --- | --- | --- | --- |
| `complaint_type` | `ComplaintType` | ✅ | `wrong_information` \| `agent_behaviour` \| `late_response` \| `payment_issue` \| `booking_issue` \| `property_condition` \| `other` |
| `description` | string | ✅ | 10–5000 |
| `subject` | string \| null | — | ≤ 255 — derived from the type when omitted |
| `ticket_id` | string (uuid) \| null | — | Attach to an existing ticket instead of raising one |

**`201` — `ComplaintResponse`** → `id`, `ticket_id`, `complaint_type`, `description`, `status`,
`resolution`, `resolved_at`, timestamps.

**Errors** — `404 ticket_not_found` when `ticket_id` names a ticket the account does not own

### `GET /api/v1/support/complaints`

Filterable by `status` (`submitted` \| `under_review` \| `resolved` \| `dismissed`). Paginated.

---

### `POST /api/v1/support/refunds`

Opens a refund request **and raises a ticket**. 🔒 **Auth required.** → `201 Created`

**Request body — `RefundCreate`**

| Field | Type | Required | Constraints |
| --- | --- | --- | --- |
| `amount` | number \| string | ✅ | > 0 |
| `currency` | string | — | Exactly 3 chars, default `PKR` |
| `reason` | string | ✅ | 10–5000 |
| `ticket_id` | string (uuid) \| null | — | Attach to an existing ticket |

**`201` — `RefundResponse`** → `id`, `ticket_id`, `amount`, `currency`, `reason`, `status`,
`decision_note`, `processed_at`, timestamps.

The workflow: **`pending` → `approved` → `processing` → `completed`**, or **`rejected`** with a
reason in `decision_note`. A request opens as `pending`.

> **`amount` comes back as a decimal string.** Send it as a string too. This figure is quoted to
> a customer and would be reconciled against a payment processor; binary floats have no place in
> either.

### `GET /api/v1/support/refunds`

Filterable by `status`. Paginated.

### `GET /api/v1/support/refunds/summary`

**`200` — `RefundSummary`** → `pending` (count), `outstanding_amount` (decimal string),
`currency`.

---

### `POST /api/v1/support/escalate`

Hands a conversation to a human agent. 🔒 **Auth required.**

**Request body — `EscalationRequest`**

| Field | Type | Required | Description |
| --- | --- | --- | --- |
| `ticket_id` | string (uuid) \| null | — | Ticket to escalate. **Omit and a ticket is raised first**, so a customer who has filed nothing can still reach a person in one call. |
| `reason` | string \| null | — | Why the assistant could not help (≤ 5000) |

**`200` — `EscalationResponse`**

```json
{
  "ticket": { "ticket_number": "QRY-7A9EE4", "status": "pending", "priority": "high", "escalated": true, "…": "…" },
  "reference": "QRY-7A9EE4",
  "estimated_wait_minutes": 15,
  "message": "I have passed this to a human agent. Your reference is **QRY-7A9EE4** and someone will be with you in about 15 minutes during office hours."
}
```

**Errors** — `404 ticket_not_found` · `409 ticket_closed` (already resolved — raise a new one)

> The ticket is marked `escalated`, moved to `pending` and lifted to `high` priority.
> `message` is pre-written **Markdown** ready to drop into a chat transcript.
> No agent is actually paged — the routing is mocked, but the state change is real.

---

## Module · Company

`/api/v1/company` — 2 endpoints, both **public**.

| Method | Path | Auth | Summary |
| --- | --- | --- | --- |
| `GET` | `/company` | — | Company profile |
| `GET` | `/company/branches` | — | List offices |

### `GET /api/v1/company`

**`200` — `CompanyResponse`** → `name`, `tagline`, `description`, `founded_year`, `email`,
`phone`, `whatsapp`, `website`, `services[]`, `working_hours[]`, `branches[]`, `social_links`,
`visit_hours`.

**`WorkingHoursResponse`** → `days`, `opens`, `closes`, `is_closed`.
**`BranchResponse`** → `name`, `city`, `address`, `phone`, `latitude`, `longitude`, `is_head_office`.

> `visit_hours` is a two-item list of `HH:MM` strings and **matches the rule the visit endpoints
> enforce** — read your booking-form bounds from it.
> `social_links` is an open map keyed by network (`facebook`, `instagram`, `linkedin`, `x`,
> `youtube`). Iterate it rather than assuming keys.

### `GET /api/v1/company/branches`

| Parameter | In | Type | Description |
| --- | --- | --- | --- |
| `city` | query | string | Restrict to one city |

**`200` — `BranchResponse[]`** — each carries coordinates, ready to pin on a map.

---

## Module · Notifications

`/api/v1/notifications` — 6 endpoints. All require authentication.

| Method | Path | Auth | Summary |
| --- | --- | --- | --- |
| `GET` | `/notifications` | ✅ | List my notifications |
| `DELETE` | `/notifications` | ✅ | Clear my notifications |
| `GET` | `/notifications/unread-count` | ✅ | My unread count |
| `PATCH` | `/notifications/read-all` | ✅ | Mark everything read |
| `PATCH` | `/notifications/{notification_id}/read` | ✅ | Mark one read |
| `DELETE` | `/notifications/{notification_id}` | ✅ | Delete a notification |

### The notification object

**`NotificationResponse`**

| Field | Type | Description |
| --- | --- | --- |
| `id` | string (uuid) | Identifier |
| `type` | `NotificationType` | The specific event — 20 values, see [Enumerations](#enumerations) |
| `category` | `NotificationCategory` | `chat` \| `search` \| `property` \| `support` \| `account` \| `system` \| `image` |
| `priority` | `NotificationPriority` | `low` \| `normal` \| `high` \| `critical` |
| `title` | string | Short headline |
| `message` | string | Body text |
| `icon` | string \| null | Icon identifier, e.g. `life-buoy`, `calendar-check`, `key`, `sparkles` |
| `read` | boolean | Whether the user has seen it |
| `read_at` | string (date-time) \| null | When it was read |
| `action_url` | string \| null | Where to navigate on click, e.g. `/support/tickets/{id}` |
| `metadata` | object | Structured context — often carries the related record's id |
| `created_at` · `updated_at` | string (date-time) | UTC |

> `icon` is a **name**, not a URL — map it onto your icon set. The values in use are Lucide-style
> identifiers.
> Notifications are written from **background tasks**, so one may appear a moment *after* the
> request that caused it returns. Refresh the badge shortly after an action, or on focus.

---

### `GET /api/v1/notifications`

| Parameter | In | Type | Default | Description |
| --- | --- | --- | --- | --- |
| `category` | query | `NotificationCategory` | — | Restrict to one grouping |
| `unread` | query | boolean | `false` | Only entries not yet seen |
| `page` · `page_size` · `sort_by` · `sort_order` | query | | | Standard pagination |

**`200` — `NotificationResponse[]`**, newest first.

### `GET /api/v1/notifications/unread-count`

**`200` — `UnreadCountResponse`**

```json
{ "unread": 7, "by_category": { "property": 1, "support": 3, "account": 3 } }
```

> The total is **cached** — a badge is read on nearly every page load while it changes rarely —
> and adjusted as entries are read or removed. A cache miss falls back to counting in the
> database, so the number is always correct, just occasionally slower. Poll it at a relaxed
> interval (30–60 s) or refresh on window focus.

### `PATCH /api/v1/notifications/{notification_id}/read`

**`200` — `NotificationResponse`** · **Errors** — `404 notification_not_found`

> **Idempotent** — marking an already-read entry succeeds and preserves the original `read_at`.

### `PATCH /api/v1/notifications/read-all`

**`200` — `MarkedReadResponse`** → `{ "updated": 7 }`

> Only unread rows are touched, so earlier `read_at` stamps survive and the count is meaningful.

### `DELETE /api/v1/notifications/{notification_id}` · `DELETE /api/v1/notifications`

**`200` — `ClearedResponse`** → `{ "deleted": 1 }` / `{ "deleted": 7 }`

---

## Module · Activity

`/api/v1/activity` — 3 endpoints. All require authentication. An **append-only audit timeline**.

| Method | Path | Auth | Summary |
| --- | --- | --- | --- |
| `GET` | `/activity` | ✅ | My activity timeline |
| `GET` | `/activity/recent` | ✅ | My recent activity |
| `DELETE` | `/activity` | ✅ | Clear my timeline |

**`ActivityResponse`**

| Field | Type | Description |
| --- | --- | --- |
| `id` | string (uuid) | Identifier |
| `activity_type` | `ActivityType` | 20 values — see [Enumerations](#enumerations) |
| `title` | string | Short human-readable summary |
| `description` | string \| null | Longer explanation |
| `metadata` | object | Structured context |
| `ip_address` | string \| null | Address the request came from |
| `user_agent` | string \| null | Client that made it |
| `created_at` · `updated_at` | string (date-time) | UTC |

### `GET /api/v1/activity`

| Parameter | In | Type | Description |
| --- | --- | --- | --- |
| `type` | query | `ActivityType` | Restrict to one kind of action |
| `page` · `page_size` · `sort_by` · `sort_order` | query | | Standard pagination |

**`200` — `ActivityResponse[]`**, newest first.

### `GET /api/v1/activity/recent`

| Parameter | In | Type | Default | Constraints |
| --- | --- | --- | --- | --- |
| `limit` | query | integer | `20` | 1–100 |

**`200` — `ActivityResponse[]`** — no pagination; the shape a dashboard widget wants.

### `DELETE /api/v1/activity`

**`200` — `ClearedResponse`** → `{ "deleted": 42 }`

> Erasing the timeline does **not** erase the records it describes — conversations, tickets and
> visits are untouched. Say so in your confirmation dialog.
> `ip_address` is only populated when the deployment sits behind a proxy it trusts; otherwise it
> records the immediate peer.

---

## Module · Uploads

`/api/v1/upload` — 3 endpoints. All require authentication. See [File uploads](#file-uploads)
for formats, limits and the validation model.

| Method | Path | Auth | Summary |
| --- | --- | --- | --- |
| `POST` | `/upload/avatar` | ✅ | Upload an avatar |
| `POST` | `/upload/attachment` | ✅ | Upload an attachment |
| `DELETE` | `/upload/{key}` | ✅ | Delete an uploaded file |

### `POST /api/v1/upload/avatar`

Stores a profile picture **and sets it on the account**. `multipart/form-data`. → `201 Created`

| Part | Type | Required | Accepted |
| --- | --- | --- | --- |
| `file` | binary | ✅ | `image/jpeg`, `image/png`, `image/webp` |

```bash
curl -X POST http://localhost:8000/api/v1/upload/avatar \
  -H "Authorization: Bearer $ACCESS" -F 'file=@me.png'
```

**`201` — `UploadResponse`**

```json
{
  "key": "avatars/76d621fa18534fc68ab26f603ccf7a34.png",
  "url": "/media/avatars/76d621fa18534fc68ab26f603ccf7a34.png",
  "filename": "me.png",
  "content_type": "image/png",
  "size_bytes": 70
}
```

> Raises an `avatar_updated` notification and an `avatar_changed` activity entry.

### `POST /api/v1/upload/attachment`

Stores a file ready to attach to a chat message. → `201 Created`

**Accepted:** `image/jpeg`, `image/png`, `image/webp`, `image/gif`, `application/pdf`,
`text/plain`, `application/vnd.openxmlformats-officedocument.wordprocessingml.document` (.docx)

**`201` — `UploadResponse`**

### `DELETE /api/v1/upload/{key}`

Removes a stored file by its **storage key** (the path may contain slashes:
`/api/v1/upload/attachments/6f1c9a2e.png`).

**`200` — `ClearedResponse`** → `{ "deleted": 1 }` or `{ "deleted": 0 }`

> Deleting a file that is already gone is **not** an error — the caller's intent already holds.

---

## Module · Image Generation

`/api/v1/images` — 5 endpoints. All require authentication.

| Method | Path | Auth | Summary |
| --- | --- | --- | --- |
| `POST` | `/images/generate` | ✅ | Generate an image |
| `GET` | `/images/history` | ✅ | My generated images |
| `GET` | `/images/statistics` | ✅ | My image statistics |
| `GET` | `/images/{image_id}` | ✅ | Get a generated image |
| `DELETE` | `/images/{image_id}` | ✅ | Delete a generated image |

---

### `POST /api/v1/images/generate`

Generates an image and returns the job. 🔒 **Auth required.** → `201 Created`

**Request body — `GenerateImageRequest`**

| Field | Type | Required | Constraints | Description |
| --- | --- | --- | --- | --- |
| `prompt` | string | ✅ | 3–2000 | What to draw |
| `negative_prompt` | string \| null | — | ≤ 2000 | What to keep out |
| `width` | integer | — | 128–2048, default `1024` | Width in pixels |
| `height` | integer | — | 128–2048, default `1024` | Height in pixels |
| `seed` | integer \| null | — | ≥ 0 | Reproduce an earlier result |
| `quality` | `ImageQuality` \| null | — | | Defaults to the saved preference |
| `provider` | `ImageProvider` \| null | — | | Defaults to the deployment's |

**`201` — `GeneratedImageResponse`**

```json
{
  "id": "88724d5a-9cca-4d7c-9c81-05a06c124e11",
  "prompt": "a small red cube on white",
  "negative_prompt": null,
  "provider": "pollinations",
  "status": "completed",
  "quality": "standard",
  "width": 256,
  "height": 256,
  "seed": null,
  "image_url": "/media/generated-images/88724d5a9cca4d7c9c8105a06c124e11.jpg",
  "error": null,
  "generation_time_ms": 1648,
  "created_at": "…",
  "updated_at": "…"
}
```

> ### ⚠️ Check `status`, not the HTTP code
>
> A **provider failure comes back as `201` with `status: "failed"`** and the reason in `error` —
> not as an HTTP error. The job row is written before the provider is called, and raising would
> roll the transaction back and take that record with it, so a failed attempt would vanish from
> the history instead of explaining itself.
>
> ```json
> { "status": "failed", "image_url": null, "error": "The image provider rejected the request (502)." }
> ```
>
> `image_url` is populated **only** when `status` is `completed`.

**The one case that *is* an HTTP error:** naming a provider this deployment has not configured
returns **`502 image_generation_failed`** and writes no history, because nothing was attempted:

```json
{
  "code": "image_generation_failed",
  "message": "The openai image provider is not configured on this deployment. It requires an OpenAI API key and the images client.",
  "details": { "provider": "openai", "requires": "an OpenAI API key and the images client" }
}
```

**Other errors** — `422 validation_error`

> Generation is slow — allow **up to 120 seconds** and show progress. A successful job raises an
> `image_generated` notification; a failure records an activity entry but deliberately raises no
> notification, since the failure is already in the response being read.

---

### `GET /api/v1/images/history`

| Parameter | In | Type | Description |
| --- | --- | --- | --- |
| `status` | query | `ImageStatus` | `pending` \| `processing` \| `completed` \| `failed` |
| `page` · `page_size` · `sort_by` · `sort_order` | query | | Standard pagination |

**`200` — `GeneratedImageResponse[]`**, newest first. Failed jobs are **included** and carry
their reason; filter with `status=completed` to hide them.

### `GET /api/v1/images/statistics`

**`200` — `ImageStatisticsResponse`**

```json
{ "total": 1, "completed": 1, "failed": 0, "providers_available": ["pollinations"] }
```

> **`providers_available` is the live list.** Build a provider picker from it — everything else
> in `ImageProvider` is declared but unconfigured and will return 502.

### `GET /api/v1/images/{image_id}` · `DELETE /api/v1/images/{image_id}`

**`200` — `GeneratedImageResponse`** / **`ClearedResponse`**. **Errors** — `404 image_not_found`

> Delete removes the stored file **first**; if that fails the row is kept, so a history entry
> never points at a file that is gone.

---

## Module · Favourites

`/api/v1/favorites` — 7 endpoints. All require authentication. A favourite is a **pointer, not a
copy**: it stores which entity was saved plus whatever payload you pass, so a list can be
rendered later without calling the upstream provider again.

| Method | Path | Auth | Summary |
| --- | --- | --- | --- |
| `POST` | `/favorites` | ✅ | Save a favourite |
| `GET` | `/favorites` | ✅ | List my favourites |
| `DELETE` | `/favorites` | ✅ | Remove favourites (bulk) |
| `GET` | `/favorites/categories` | ✅ | My favourite categories |
| `GET` | `/favorites/{favorite_id}` | ✅ | Get one favourite |
| `PATCH` | `/favorites/{favorite_id}` | ✅ | Edit a favourite |
| `DELETE` | `/favorites/{favorite_id}` | ✅ | Remove a favourite |

**Request body — `AddFavoriteRequest`**

| Field | Type | Required | Constraints | Description |
| --- | --- | --- | --- | --- |
| `title` | string | ✅ | 1–255 | Display title |
| `type` | `FavoriteType` | — | default `other` | `business` \| `place` \| `property` \| `hotel` \| `restaurant` \| `conversation` \| `search` \| `other` |
| `external_id` | string | ✅ | 1–255 | Identifier in the upstream provider |
| `item_metadata` | object | — | | Payload kept alongside the bookmark |

**`FavoriteResponse`** → `id`, `user_id`, `title`, `type`, `external_id`, `metadata`,
`created_at`, `updated_at`.

> **Saving the same entity twice is not an error** — the second call refreshes the title and
> payload. A place whose phone number changed should update the bookmark, not fail with a
> conflict.
> Note the asymmetry: you **send** `item_metadata`, you **receive** `metadata`.

`GET /favorites` accepts `type` and `q`, plus standard pagination; `sort_by` accepts
`created_at`, `updated_at`, `title`, `type`.
`GET /favorites/categories` returns `FavoriteStats` → `total` and per-category counts.

---

## Module · Dashboard

### `GET /api/v1/dashboard`

One request answering "what have I been doing here". 🔒 **Auth required.**

Aggregates chat and search activity, saved items, model usage and a recent-activity feed.

> Built for a landing screen — prefer it over firing six separate list requests on load.

---

## Module · Health & Meta

7 endpoints, all **public**.

| Method | Path | Summary |
| --- | --- | --- |
| `GET` | `/` | Service root |
| `GET` | `/api/v1` | API root |
| `GET` | `/api/v1/version` | Version information |
| `GET` | `/api/v1/health` | Aggregate health check |
| `GET` | `/api/v1/health/live` | Liveness probe |
| `GET` | `/api/v1/health/ready` | Readiness probe |
| `GET` | `/api/v1/health/dependencies` | Dependency status |

### `GET /api/v1/health`

**`200` — `HealthCheck`**

```json
{
  "status": "healthy",
  "app_name": "Queryly",
  "version": "1.0.0",
  "environment": "development",
  "uptime_seconds": 412.8,
  "timestamp": "2026-08-05T21:07:57Z",
  "components": [
    { "name": "application", "status": "healthy", "latency_ms": null, "details": {} },
    { "name": "database",    "status": "healthy", "latency_ms": 42.1, "details": {} },
    { "name": "redis",       "status": "healthy", "latency_ms": 12.7, "details": {} }
  ]
}
```

> A dependency being down leaves the service **up and reporting itself degraded** rather than
> crash-looping. `/health/live` answers without touching any dependency — use it for a liveness
> probe; use `/health/ready` for readiness.

### `GET /api/v1/version`

**`200` — `VersionInfo`** → `app_name`, `version`, `api_version`, `environment`, `python_version`.

### `GET /` and `GET /api/v1`

**`200` — `ServiceInfo`** → `app_name`, `version`, `environment`, `description`, `docs_url`,
`health_url`.

---

## Module · Administration

13 endpoints. **Every one requires `role: "admin"`** and answers `403 forbidden` otherwise.

| Method | Path | Summary |
| --- | --- | --- |
| `GET` | `/admin/users` | List accounts |
| `GET` | `/admin/users/statistics` | Account statistics |
| `GET` | `/admin/users/{user_id}` | Inspect an account |
| `POST` | `/admin/users/{user_id}/enable` | Enable an account |
| `POST` | `/admin/users/{user_id}/disable` | Disable an account |
| `DELETE` | `/admin/users/{user_id}` | Close an account |
| `GET` | `/admin/statistics` | Platform statistics |
| `GET` | `/admin/statistics/database` | Database statistics |
| `GET` | `/admin/statistics/redis` | Redis statistics |
| `GET` | `/admin/statistics/cache` | Cache statistics |
| `GET` | `/users` | Search accounts |
| `GET` | `/users/statistics` | Account statistics |
| `POST` | `/users/{user_id}/reactivate` | Reactivate an account |

`GET /admin/users` accepts `q`, `is_active`, `is_verified`, **`role`** and `include_deleted`,
plus standard pagination.

> **Filter by `role`, not `is_superuser`.** `is_superuser` is derived and is not a filterable
> column; passing it is rejected.
> An administrator cannot disable, close or demote **their own** account, and **the last
> remaining administrator cannot be closed** (`403 forbidden`).
> `GET /admin/users/{user_id}` returns `AdminUserDetail` — identity, flags and per-aggregate
> counts (conversations, messages, searches, favourites, total tokens).

---

## Module · Operations

6 endpoints under `/api/v1/system`.

| Method | Path | Auth | Summary |
| --- | --- | --- | --- |
| `GET` | `/system/health` | — | Deep health report |
| `GET` | `/system/metrics` | admin | Runtime metrics for this worker |
| `DELETE` | `/system/metrics` | admin | Reset the metrics counters |
| `GET` | `/system/cache` | admin | Cache state and effectiveness |
| `DELETE` | `/system/cache` | admin | Purge cached payloads |
| `POST` | `/system/maintenance` | admin | Run the housekeeping jobs |

### `GET /api/v1/system/health`

**Public** — deliberately, so an orchestrator can read it without holding credentials. A fuller
picture than `/health`: dependency status alongside connection-pool usage, upstream latency,
throughput, error counts and cache hit rate.

**Dependency hostnames are redacted from this response.** An anonymous caller has no use for
them and they name the infrastructure. An administrator reads them from
`/admin/statistics/database` and `/admin/statistics/redis`.

It always answers `200`, so the report stays readable while things are broken — use
`/health/ready` for a readiness gate.

> The other five routes require `role: "admin"` and answer `403 forbidden` otherwise.
> Metrics are **per worker process**, not cluster-wide. `POST /system/maintenance` runs the
> retention sweeps (empty conversations, expired credentials, stale cache rows, temporary files).

---

## Streaming (SSE)

Two endpoints stream: `POST /api/v1/chat/stream` and `POST /api/v1/search/stream`.

### Protocol

| Property | Value |
| --- | --- |
| Method | `POST` (**not** `GET` — `EventSource` cannot be used) |
| `Content-Type` (request) | `application/json` |
| `Content-Type` (response) | `text/event-stream` |
| Auth | `Authorization: Bearer <access_token>` |
| Framing | One `data: <json>` line per event, blank line between events |
| Terminator | `data: [DONE]` |
| Response headers | `Cache-Control: no-cache, no-transform`, `X-Accel-Buffering: no`, `Connection: keep-alive` |

**These endpoints do not use the JSON envelope** — they are the only exception in the API.

Every event payload carries an `event` field naming its type.

### Chat stream events

| Event | When | Payload |
| --- | --- | --- |
| `start` | Once, before any token | `conversation_id`, `title`, `model`, `created`, `user_message_id` |
| `delta` | Repeatedly | `content` — a fragment to **append** |
| `done` | Once, terminal | `conversation_id`, `message_id`, `model`, `usage`, `finish_reason`, `latency_ms` |
| `error` | Instead of `done` | `code`, `message` |

**Verified trace** (`POST /chat/stream` with `{"message": "Say hello in 4 words."}`):

```
data: {"event":"start","conversation_id":"32f345fc-fcba-4841-b960-8af690f67860","title":"Say hello in 4 words.","model":"llama-3.3-70b-versatile","created":true,"user_message_id":"a1dccdfa-ab10-4146-8e6a-77791ca40c10"}

data: {"event":"delta","content":"Hello"}

data: {"event":"delta","content":" to"}

data: {"event":"delta","content":" you"}

data: {"event":"done","conversation_id":"32f345fc-fcba-4841-b960-8af690f67860","message_id":"1640a991-d21d-4167-8d35-38d8d9ba8fab","model":"llama-3.3-70b-versatile","usage":{"prompt_tokens":133,"completion_tokens":6,"total_tokens":139,"estimated":false},"finish_reason":"stop","latency_ms":294.48}

data: [DONE]
```

### Search stream events

The search stream adds two events **before** generation begins:

| Event | When | Payload |
| --- | --- | --- |
| `decision` | First | `decision` — `{ needs_search, category, query, reason, confidence, decided_by }` |
| `sources` | After searching, if it searched | `results` — an array of `SearchResult` |
| `start` · `delta` · `done` · `error` | As for chat | |

**Verified order:** `decision` → `sources` → `start` → `delta`… → `done` → `[DONE]`

This is what lets you show a real progress sequence:

```
decision  → "Searching the web…"   (decision.reason explains why)
sources   → render source cards     (before a single token arrives)
start     → open the message bubble
delta …   → stream text into it
done      → show usage, finalise
```

### Whitespace is significant

A `delta` fragment is often **just the space between two words** (`" to"` above). Concatenate
fragments exactly as received. Do not trim them — the reply will lose its spacing.

### Client implementation

`EventSource` **cannot be used**: it only issues `GET` and cannot set an `Authorization` header.
Use `fetch` with a streaming reader.

```ts
async function streamChat(
  message: string,
  accessToken: string,
  onEvent: (event: any) => void,
  signal?: AbortSignal,
) {
  const response = await fetch("/api/v1/chat/stream", {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      Authorization: `Bearer ${accessToken}`,
    },
    body: JSON.stringify({ message }),
    signal,
  });

  // Failures BEFORE the stream opens are ordinary JSON errors.
  if (!response.ok) {
    const body = await response.json();
    throw new Error(body.meta?.error?.code ?? "stream_failed");
  }

  const reader = response.body!.getReader();
  const decoder = new TextDecoder();
  let buffer = "";

  while (true) {
    const { done, value } = await reader.read();
    if (done) break;

    buffer += decoder.decode(value, { stream: true });
    const lines = buffer.split("\n");
    buffer = lines.pop() ?? "";          // keep the incomplete tail

    for (const line of lines) {
      if (!line.startsWith("data: ")) continue;
      const payload = line.slice(6);
      if (payload === "[DONE]") return;
      onEvent(JSON.parse(payload));
    }
  }
}
```

Consuming it:

```ts
let text = "";
let conversationId: string | null = null;

await streamChat(message, accessToken, (event) => {
  switch (event.event) {
    case "decision":                       // search stream only
      setStatus(`Searching: ${event.decision.reason}`);
      break;
    case "sources":                        // search stream only
      setSources(event.results);
      break;
    case "start":
      conversationId = event.conversation_id;
      if (event.created) addConversationToSidebar(event);
      break;
    case "delta":
      text += event.content;               // exact concatenation — no trimming
      setStreamingText(text);
      break;
    case "done":
      finalise({ id: event.message_id, content: text, usage: event.usage });
      break;
    case "error":
      showError(event.code, event.message);
      break;
  }
});
```

### Connection lifecycle and error handling

| Stage | Behaviour |
| --- | --- |
| **Before the stream opens** | Auth, validation, rate-limit and duplicate-request failures return an **ordinary JSON error** with a real status code. Check `response.ok`. |
| **After the stream opens** | The status is already `200`, so a failure arrives as a final **`error` event** instead. Handle both paths. |
| **Mid-stream failure** | Whatever text arrived is still persisted; the transcript stays coherent. |
| **Client disconnect** | Aborting the fetch stops generation server-side. The user's message and any partial reply are already saved. |
| **Completion** | Always terminated by `data: [DONE]`. Treat its absence as an abnormal end. |

> **The user's message and the conversation are persisted before the first token is emitted**, so
> a client that disconnects mid-stream still leaves a coherent transcript. After any interruption
> you can safely re-fetch `GET /chat/messages/{conversation_id}` to resynchronise.
> Pass an `AbortSignal` and wire it to a stop button.

---

## File uploads

### Endpoints

| Endpoint | Purpose | Sets profile picture | Raises notification |
| --- | --- | --- | --- |
| `POST /api/v1/upload/avatar` | Profile picture | ✅ | ✅ |
| `POST /api/v1/upload/attachment` | Chat attachment | — | — |
| `POST /api/v1/users/me/profile-picture` | Profile picture (legacy) | ✅ | — |
| `DELETE /api/v1/upload/{key}` | Remove a stored file | — | — |

All take `multipart/form-data` with a single part named `file`.

### Supported formats

| Endpoint | Accepted content types |
| --- | --- |
| **Avatar** | `image/jpeg`, `image/png`, `image/webp` |
| **Attachment** | `image/jpeg`, `image/png`, `image/webp`, `image/gif`, `application/pdf`, `text/plain`, `application/vnd.openxmlformats-officedocument.wordprocessingml.document` (.docx) |

An avatar takes the narrower set deliberately: it is re-displayed in a fixed frame, so an
animated GIF has nothing to offer there.

### Maximum size

**5 MB** by default. Read the live value from `GET /api/v1/app/config` → `max_upload_size_mb` and
validate client-side before uploading — it saves the round trip.

Oversized files return **`413 file_too_large`**:

```json
{ "code": "file_too_large", "message": "The file must be at most 5.0 MB.", "details": { "max_size_bytes": 5242880 } }
```

The limit is enforced **as the file is read**, chunk by chunk, so an oversized upload is refused
after one chunk rather than after it has all been buffered. Lying about `Content-Length` gains
nothing.

### Validation — how the format is decided

> **Every file is identified by its bytes, never by what the client claims.** A browser will
> happily send `Content-Type: image/png` for a shell script, and a filename extension is just as
> forgeable.

Each upload is matched against a table of magic numbers:

| Format | Leading bytes |
| --- | --- |
| PNG | `89 50 4E 47 0D 0A 1A 0A` |
| JPEG | `FF D8 FF` |
| WEBP | `RIFF` … `WEBP` at offset 8 |
| PDF | `%PDF-` |
| DOCX | `PK 03 04` |
| **Plain text** | *No magic number.* Accepted if it decodes as UTF-8 **and** contains no NUL byte. |

A mismatch returns **`422 unsupported_file_type`**:

```json
{
  "code": "unsupported_file_type",
  "message": "This file type is not supported here.",
  "details": {
    "allowed_types": ["image/jpeg", "image/png", "image/webp"],
    "detected_type": null
  }
}
```

`detected_type` is `null` when the bytes matched nothing at all — which is what a mislabelled
script produces. Surface `allowed_types` in your error message.

### Filenames

**The name you send never reaches the filesystem.** The stored path is generated server-side from
a UUID. Your filename is sanitised down to its final path segment and echoed back as `filename`
for display only.

Sending `../../../etc/passwd.png` stores the file at
`attachments/7631daa352e34b5ca7b7da7b4ba65c16.png` and echoes `passwd.png`. There is no traversal
to exploit.

### `key` vs `url`

```json
{
  "key": "attachments/6f1c9a2e1f4b4a2c9c3d8b7a5e2f1d90.png",
  "url": "/media/attachments/6f1c9a2e1f4b4a2c9c3d8b7a5e2f1d90.png",
  "filename": "floor-plan.png",
  "content_type": "image/png",
  "size_bytes": 248130
}
```

> **Persist the `key`, not the `url`.** A change of storage backend invalidates a URL but not a
> key. Delete takes a key. `url` is relative to the API host in the current local-storage
> configuration — resolve it against your base URL.

### Attaching to a chat message

Upload first, then carry the returned metadata in the message's `attachments` array. The
attachment descriptor shape (`AttachmentMetadata`) is `filename`, `size_bytes`, `mime_type`,
`url`, `width`, `height`. Nothing is processed server-side — the fields exist so a client can
render an attachment without fetching it first.

---

## Enumerations

Every enum the API accepts or returns. Values are **lower_snake_case** strings.

### Accounts

| Enum | Values |
| --- | --- |
| `UserRole` | `user`, `support_agent`, `admin` |
| `Theme` | `light`, `dark`, `system` |
| `ImageQuality` | `low`, `standard`, `high` |

### Chat & search

| Enum | Values |
| --- | --- |
| `MessageRole` | `system`, `user`, `assistant`, `tool` |
| `SearchType` | `web`, `news`, `technology`, `programming`, `company`, `product`, `medical`, `education`, `travel`, `finance`, `sports`, `science`, `chat`, `map`, `business`, `property`, `hotel`, `restaurant`, `plumber`, `electrician`, `other` |
| `FavoriteType` | `business`, `place`, `property`, `hotel`, `restaurant`, `conversation`, `search`, `other` |

### Maps

| Enum | Values |
| --- | --- |
| `PlaceSortOrder` | `relevance`, `distance`, `rating`, `name` |
| `PlaceCategory` | `plumber`, `electrician`, `mechanic`, `barber`, `salon`, `restaurant`, `cafe`, `coffee_shop`, `hotel`, `airbnb`, `hospital`, `clinic`, `pharmacy`, `bank`, `atm`, `mosque`, `church`, `school`, `university`, `shopping_mall`, `supermarket`, `property_agency`, `rental_home`, `apartment`, `gym`, `coworking_space`, `petrol_station`, `taxi_service`, `bus_stop`, `train_station`, `airport`, `police_station`, `government_office`, `post_office` |

### Real estate

| Enum | Values |
| --- | --- |
| `PropertyType` | `apartment`, `house`, `villa`, `plot`, `office`, `shop`, `warehouse` |
| `ListingType` | `sale`, `rent` |
| `PropertyStatus` | `available`, `reserved`, `sold`, `rented`, `off_market` |
| `FurnishingStatus` | `unfurnished`, `semi_furnished`, `furnished` |
| `VisitStatus` | `scheduled`, `confirmed`, `rescheduled`, `completed`, `cancelled`, `no_show` |

### Support

| Enum | Values |
| --- | --- |
| `TicketCategory` | `booking_issue`, `payment_issue`, `property_issue`, `refund`, `complaint`, `technical_issue`, `other` |
| `TicketPriority` | `low`, `normal`, `high`, `urgent` |
| `TicketStatus` | `open`, `pending`, `resolved`, `closed` |
| `ComplaintType` | `wrong_information`, `agent_behaviour`, `late_response`, `payment_issue`, `booking_issue`, `property_condition`, `other` |
| `ComplaintStatus` | `submitted`, `under_review`, `resolved`, `dismissed` |
| `RefundStatus` | `pending`, `approved`, `rejected`, `processing`, `completed` |

### Notifications & activity

| Enum | Values |
| --- | --- |
| `NotificationCategory` | `chat`, `search`, `property`, `support`, `account`, `system`, `image` |
| `NotificationPriority` | `low`, `normal`, `high`, `critical` |
| `NotificationType` | `chat_completed`, `chat_failed`, `search_completed`, `property_visit_scheduled`, `visit_cancelled`, `support_ticket_created`, `complaint_created`, `refund_requested`, `refund_approved`, `refund_rejected`, `account_updated`, `password_changed`, `avatar_updated`, `theme_changed`, `accent_changed`, `image_generated`, `system_announcement`, `ai_error`, `web_search_error`, `nearby_search_error` |
| `ActivityType` | `user_registered`, `login`, `logout`, `chat_started`, `message_sent`, `image_generated`, `property_search`, `nearby_search`, `web_search`, `visit_scheduled`, `support_ticket`, `complaint`, `refund`, `profile_updated`, `avatar_changed`, `password_changed`, `theme_changed`, `accent_changed`, `onboarding_completed`, `account_deleted` |

### Images

| Enum | Values |
| --- | --- |
| `ImageProvider` | `pollinations`, `openai`, `flux`, `stable_diffusion`, `comfyui` |
| `ImageStatus` | `pending`, `processing`, `completed`, `failed` |

> Only `pollinations` is configured. Read the live list from
> `GET /api/v1/images/statistics` → `providers_available`.

### Health

| Enum | Values |
| --- | --- |
| `HealthStatus` | `healthy`, `degraded`, `unhealthy` |
| `SortOrder` | `asc`, `desc` |

---

## Frontend integration guide

### 1 · Boot

```ts
// Once, before rendering. Cache it.
const { data: config } = await api.get("/app/config");
// → api_prefix, max_upload_size_mb, supported_themes,
//   supported_accent_colors, supported_languages, features, radius bounds
```

Build every picker, validator and feature toggle from this. `features.ai_chat === false` means
no provider key is configured — hide the chat entry point rather than letting it 503.

### 2 · Login and token storage

```ts
const { data } = await api.post("/auth/login", { email, password });
// data.access_token, data.refresh_token, data.expires_in, data.user

saveTokens({
  access: data.access_token,
  refresh: data.refresh_token,
  // Compute absolute expiry ONCE at receipt.
  expiresAt: Date.now() + data.expires_in * 1000,
});
```

**Where to store tokens**

| Option | Trade-off |
| --- | --- |
| In-memory | Safest against XSS; lost on reload |
| `localStorage` | Survives reload; readable by any injected script |
| `httpOnly` cookie via a BFF | Best, but needs a server component |

The backend is agnostic. If you use `localStorage`, keep a strict CSP — an access token lives 30
minutes but a **refresh token lives 30 days**.

### 3 · The refresh loop

```ts
let refreshing: Promise<string> | null = null;

async function getAccessToken(): Promise<string> {
  const t = loadTokens();
  if (Date.now() < t.expiresAt - 30_000) return t.access;   // 30 s safety margin

  // Serialise: concurrent refreshes would rotate each other out.
  refreshing ??= (async () => {
    try {
      const { data } = await api.post("/auth/refresh", { refresh_token: t.refresh });
      saveTokens({
        access: data.access_token,
        refresh: data.refresh_token,                        // BOTH are new
        expiresAt: Date.now() + data.expires_in * 1000,
      });
      return data.access_token;
    } finally {
      refreshing = null;
    }
  })();

  return refreshing;
}
```

> **Rotation means one refresh at a time.** If two tabs refresh with the same token, one wins and
> the other gets `401 revoked_token`. Serialise with a shared promise, and across tabs with a
> `BroadcastChannel` or a `localStorage` lock.
> On `revoked_token`, **do not retry** — clear tokens and route to sign-in.

### 4 · Protected requests

```ts
api.interceptors.request.use(async (cfg) => {
  cfg.headers.Authorization = `Bearer ${await getAccessToken()}`;
  return cfg;
});

api.interceptors.response.use(
  (res) => res.data.data,                     // unwrap the envelope
  async (err) => {
    const code = err.response?.data?.meta?.error?.code;

    if (code === "expired_token") return api.request(err.config);   // getAccessToken refreshes
    if (code === "revoked_token" || code === "invalid_token") { signOut(); }
    if (code === "inactive_user") { showDeactivatedScreen(); }
    if (err.response?.status === 429) {
      const wait = Number(err.response.headers["retry-after"] ?? 5);
      await sleep(wait * 1000);
      return api.request(err.config);
    }
    throw new ApiError(code, err.response?.data?.message);
  },
);
```

### 5 · Chat flow

```
new message
  ├─ no conversation_id → POST /chat (or /chat/stream) → response.created === true
  │                                                    → insert thread into sidebar
  └─ has conversation_id → same call with the id

render      → GET /chat/messages/{id}   (oldest first)
sidebar     → GET /chat/conversations   (pinned first, then activity)
regenerate  → POST /chat/messages/{id}/regenerate   { temperature: 1.2 }
edit        → PATCH /chat/messages/{message_id}     { content }
search      → GET /chat/search?q=…
```

Disable the send button while a request is in flight — a double-tap earns `409 duplicate_request`.

**Rendering revisions.** Skip messages carrying `superseded_by_id` to show only the current
thread; keep them if you offer "show other attempts". `edited: true` means `previous_versions`
holds what the message used to say.

### 6 · Streaming flow

See [Streaming (SSE)](#streaming-sse) for the full client. In summary: `fetch` + a streaming
reader (never `EventSource`), check `response.ok` for pre-stream failures, handle a terminal
`error` event for mid-stream ones, concatenate `delta.content` **without trimming**, and stop at
`[DONE]`.

### 7 · Search flow

```ts
const result = await api.post("/search", { message, latitude, longitude });

if (result.location_required) {
  const pos = await requestGeolocation();          // ask the browser
  return api.post("/search", { message, latitude: pos.lat, longitude: pos.lng });
}

render(result.answer, result.results, result.decision.reason);
```

Never ask the user to choose between "chat" and "search" — `decision` tells you what happened
after the fact, and `decision.reason` is worth surfacing.

### 8 · Property search flow

```
GET  /properties/facets            → build the filter UI from real values
GET  /properties?city=…&…          → simple filters, shareable URL
POST /properties/search            → complex filter sets
POST /properties/recommend         → natural language or structured preferences
GET  /properties/{id}              → detail page
POST /visits                       → book a viewing
```

Parse `price` with a **decimal library**. Handle `bedrooms: null` on plots and commercial units.
Render `reasons[]` on recommendations — they explain the ranking.

### 9 · Notifications flow

```ts
// Poll the badge at a relaxed interval, and on window focus.
const { unread, by_category } = await api.get("/notifications/unread-count");

// The feed, paginated.
const items = await api.get("/notifications", { params: { page: 1, unread: true } });

// Optimistically mark read, then confirm.
await api.patch(`/notifications/${id}/read`);
```

Notifications are written by **background tasks**, so one may land a moment after the request
that caused it returns. Refresh the count shortly after an action that should produce one.

### 10 · File upload flow

```ts
// Validate client-side first, from /app/config.
if (file.size > config.max_upload_size_mb * 1024 * 1024) throw new Error("Too large");

const form = new FormData();
form.append("file", file);
const uploaded = await api.post("/upload/attachment", form);   // let the browser set the boundary

persist(uploaded.key);        // the KEY, not the url
show(uploaded.url);
```

Do not set `Content-Type` yourself on a `FormData` request — the browser must add the multipart
boundary. Client-side validation is a courtesy; the server re-checks the **bytes** regardless.

### 11 · Settings synchronisation

```ts
// On sign-in: load once into a store.
const settings = await api.get("/settings");
applyTheme(settings.theme, settings.accent_color);

// On change: PATCH only what changed; the response is the whole object.
const updated = await api.patch("/settings", { theme: "dark" });
replaceSettingsStore(updated);      // authoritative — replace, don't merge
```

Because `PATCH` returns the complete `SettingsResponse`, replace your store outright rather than
merging. Changing `theme` or `accent_color` also raises a notification.

### 12 · Onboarding

```ts
const { completed, steps } = await api.get("/onboarding");
if (!completed) runOnboarding(steps);          // steps come from the server
await api.post("/onboarding/complete");        // idempotent
```

`user.onboarding_completed` is also on every auth payload — use it to decide at sign-in without
an extra call.

---

## Project structure

```
queryly_backend/
├── app/
│   ├── main.py                  Application factory, lifespan, OpenAPI metadata
│   ├── api/v1/
│   │   ├── router.py            Aggregates every feature router
│   │   └── routes/              One module per file — the presentation layer only
│   │       ├── auth.py  users.py  settings.py
│   │       ├── chat.py  search.py  location.py
│   │       ├── properties.py  visits.py  support.py  company.py
│   │       ├── notifications.py  uploads.py
│   │       ├── favorites.py  dashboard.py
│   │       └── admin.py  system.py  health.py  version.py  root.py
│   ├── core/                    Cross-cutting infrastructure
│   │   ├── config.py            Pydantic settings — every value from the environment
│   │   ├── database.py          Async engine, session dependency, connection pool
│   │   ├── redis.py             Pooled client and startup validation
│   │   ├── security.py  password.py  tokens.py     JWT, Argon2id, digests
│   │   ├── dependencies.py      Every injectable — services, repositories, guards
│   │   ├── exceptions.py        Exception hierarchy and global handlers
│   │   ├── middleware.py        Request id, timing, logging, security headers, CORS, gzip
│   │   ├── rate_limit.py        Per-address and per-account limiting
│   │   ├── storage.py           File-storage backend behind a protocol
│   │   └── constants.py         Every literal, in one place
│   ├── models/                  SQLAlchemy models — 21 tables
│   ├── schemas/                 Pydantic request/response models
│   ├── repositories/            Data access; the only layer that writes SQL
│   ├── services/                Business rules and orchestration
│   ├── data/                    Static domain data (catalogue seed, FAQs, company profile)
│   ├── common/                  Enums, protocols and shared types
│   └── utils/                   Pure helpers — pagination, SSE, tokens, geo, dates
├── db/migrations/               Alembic environment and revisions
├── tests/                       Test suite
├── scripts/                     Connectivity check, catalogue seed, dev/prod runners
├── media/                       Local file store (avatars, attachments, generated images)
└── logs/                        Rotating application, error and access logs
```

**The layering rule:** a route never contains business logic. It validates, calls a service and
renders a response. Services own the rules; repositories own the queries.

---

## Changelog

### Version 1.0.0

First complete release. **106 endpoints across 21 tags**, backed by 21 database tables.

**Modules implemented**

| Module | Endpoints | Highlights |
| --- | --- | --- |
| Authentication | 12 | JWT with database-backed refresh rotation, replay detection, opaque single-use reset and verification links, session listing, sign-out everywhere |
| Users | 8 | Profile, account info, avatar, deactivation, soft-delete, public profiles |
| Settings & onboarding | 5 | Unified preferences across two tables, first-run flow, public app config |
| AI Chat | 19 | Groq completions, SSE streaming, message editing with retained history, reply regeneration, chat search, per-completion usage ledger with cost estimates |
| Web Search | 6 | Automatic search routing, Tavily sources with ranking, streamed decision/sources events, history |
| Maps & Places | 10 | Nominatim geocoding, Overpass nearby search across 34 place categories, stored user location, history |
| Properties | 5 | Catalogue browse, filtered search, facets, scored recommendations from natural language |
| Property Visits | 5 | Booking with slot rules, reschedule, cancel, duplicate-booking protection |
| Customer Support | 11 | Tickets with quotable references, complaints, refund workflow, human escalation, FAQ library |
| Company | 2 | Profile, offices with coordinates |
| Notifications | 6 | Feed, cached unread badge, read/clear, 20 event types across 7 categories |
| Activity | 3 | Append-only audit timeline, 20 action types |
| Uploads | 3 | Magic-byte validation, avatars and attachments, server-generated paths |
| Image Generation | 5 | Provider abstraction with Pollinations implemented, job history preserving failures |
| Favourites | 7 | Pointer-not-copy bookmarks across 8 entity types |
| Dashboard | 1 | Single-request activity summary |
| Health & Meta | 7 | Aggregate health, liveness, readiness, dependency and version reporting |
| Administration | 13 | Account moderation, platform and infrastructure statistics |
| Operations | 6 | Metrics, cache inspection, deep health, maintenance jobs |

**Cross-cutting**

- Uniform response envelope on every JSON endpoint, with `request_id` correlation throughout
- 59 stable, machine-readable error codes
- Per-address and per-account rate limiting with `X-RateLimit-*` headers
- Request de-duplication on the endpoints that cost money upstream
- Security headers, CORS, trusted-host and gzip middleware
- Background tasks for notifications and activity, so recording never blocks or fails an action

**Known limitations**

- **Email delivery is mocked.** Reset and verification links are logged; outside production the
  raw token is also returned in the response body.
- **Property, FAQ and company data are seeded fixtures**, not a live agency feed. Every source
  sits behind a narrow function so replacing it touches one package.
- **Only the `pollinations` image provider is configured.** The other four are declared and
  return a 502 naming the credential they need.
- **Human-agent escalation is mocked** — the ticket state change is real, no agent is paged.

---

*Generated from the live OpenAPI schema of a running Queryly 1.0.0 instance and verified against
real responses. Regenerate this document whenever the API surface changes.*
