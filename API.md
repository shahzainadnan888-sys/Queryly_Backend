# Queryly Backend API Documentation

**Version 1.0.0 · API `v1` · Single source of truth for frontend–backend integration**

This document describes every endpoint the Queryly backend exposes, the exact shape of every
request and response, and the conventions that apply across the whole API. It is generated from
and verified against the running service's OpenAPI document (`GET /openapi.json`, 61 paths /
77 operations) and the live responses of a running instance. Nothing here is aspirational: if it
is in this document, it exists in the backend today.

---

## Table of Contents

- [1. Project Overview](#1-project-overview)
- [2. Base URL](#2-base-url)
- [3. API Version](#3-api-version)
- [4. Authentication](#4-authentication)
- [5. Request Format](#5-request-format)
- [6. Response Format](#6-response-format)
- [7. Error Response Format](#7-error-response-format)
- [8. Status Codes](#8-status-codes)
- [9. Rate Limits](#9-rate-limits)
- [10. Pagination](#10-pagination)
- [11. Filtering](#11-filtering)
- [12. Sorting](#12-sorting)
- [13. Search Parameters](#13-search-parameters)
- [14. File Uploads](#14-file-uploads)
- [15. Streaming Responses](#15-streaming-responses)
- [16. Environment Variables Required by Frontend](#16-environment-variables-required-by-frontend)
- [17. Endpoint Reference](#17-endpoint-reference)
  - [17.1 Service & Meta](#171-service--meta)
  - [17.2 Health](#172-health)
  - [17.3 Authentication](#173-authentication)
  - [17.4 Users](#174-users)
  - [17.5 AI Chat](#175-ai-chat)
  - [17.6 Web Search](#176-web-search)
  - [17.7 Maps & Places](#177-maps--places)
  - [17.8 Favourites](#178-favourites)
  - [17.9 Dashboard](#179-dashboard)
  - [17.10 Administration](#1710-administration)
  - [17.11 Operations](#1711-operations)
- [18. Streaming Integration Guide](#18-streaming-integration-guide)
- [19. File Upload Integration Guide](#19-file-upload-integration-guide)
- [20. Error Handling](#20-error-handling)
- [21. Best Practices](#21-best-practices)
- [22. Frontend Integration Checklist](#22-frontend-integration-checklist)
- [23. TypeScript Interfaces](#23-typescript-interfaces)
- [24. Enumerations](#24-enumerations)

---

## 1. Project Overview

Queryly is an AI assistant platform with four product surfaces, all behind one HTTP API:

| Surface | What it does | Upstream |
| --- | --- | --- |
| **AI Chat** | Multi-turn conversations with an LLM, streamed or buffered. Conversations are persisted, titled, pinned, archived and searchable. | Groq (`llama-3.3-70b-versatile`) |
| **Web Search** | The assistant decides *for itself* whether a question needs the live web, searches when it does, ranks the sources and answers from them. | Tavily + Groq |
| **Maps & Places** | Forward/reverse geocoding, free-text place search and nearby-business search across 34 categories. | OpenStreetMap (Nominatim + Overpass) |
| **Account & Personalisation** | Accounts, profiles, avatars, favourites, search history, per-user dashboard, administration. | PostgreSQL + Redis |

Cross-cutting behaviour the frontend must know about:

- **Every response uses one envelope** — `{ success, message, data, meta }`. There are no bare payloads.
- **Every response carries `meta.request_id`.** Log it; quote it in bug reports.
- **Ownership is enforced by 404, not 403.** A resource that belongs to another account answers
  `404 not_found` so identifiers cannot be probed. `403` means *your role* is insufficient.
- **Graceful degradation.** If an upstream provider (Groq, Tavily, Nominatim, Overpass) is down,
  the affected endpoints fail with a `5xx` and a specific error code; the rest of the API keeps working.
- **Soft deletes.** Closing an account or disabling a user never destroys their data.

---

## 2. Base URL

| Environment | Base URL |
| --- | --- |
| Local development | `http://127.0.0.1:8000` |
| Staging / production | Whatever host the API is deployed behind (e.g. `https://api.queryly.app`) |

All versioned endpoints live under the `/api/v1` prefix:

```
<BASE_URL>/api/v1/<resource>
```

Three paths sit **outside** the version prefix:

| Path | Purpose |
| --- | --- |
| `GET /` | Service root — identity, environment, documentation links |
| `GET /docs` | Swagger UI (enabled outside production) |
| `GET /openapi.json` | Machine-readable OpenAPI 3.1 document |
| `GET /media/*` | Statically served uploads (profile pictures) when local storage is in use |

Throughout this document, routes are written as `/api/v1/...`. A route written as `/favorites`
inside the Favourites section means `<BASE_URL>/api/v1/favorites`.

---

## 3. API Version

- **API version:** `v1` (in the URL path).
- **Application version:** returned by `GET /api/v1/version` and in the `X-API-Version` response
  header on every response.
- Versioning is by URL prefix. `v1` is stable; breaking changes will ship as `/api/v2`.

```bash
curl http://127.0.0.1:8000/api/v1/version
```

```json
{
  "success": true,
  "message": "Version information retrieved.",
  "data": {
    "app_name": "Queryly",
    "version": "1.0.0",
    "api_version": "v1",
    "environment": "development",
    "python_version": "3.13.14"
  },
  "meta": { "request_id": "5a2d7bae-217d-4d05-bf8e-6c89c98b3478" }
}
```

---

## 4. Authentication

Queryly uses **stateless JWT bearer tokens** with a rotating refresh token. There are no cookies
and no server-side session; the frontend owns token storage.

### 4.1 The token pair

| Token | Lifetime (default) | Sent as | Purpose |
| --- | --- | --- | --- |
| `access_token` | **1800 s (30 min)** — see `expires_in` | `Authorization: Bearer <token>` | Authorises every protected call |
| `refresh_token` | **2592000 s (30 days)** — see `refresh_expires_in` | JSON body of `POST /auth/refresh` | Buys a new pair |

Never hard-code the lifetimes: read `expires_in` / `refresh_expires_in` from the response.

Both tokens are signed HS256 JWTs carrying `sub` (user id), `type` (`access` | `refresh`),
`jti`, `iat`, `nbf`, `exp`, `iss` (`queryly`) and `aud` (`queryly-api`). The frontend should treat
them as opaque strings — do not parse them for authorisation decisions.

### 4.2 Registration

`POST /api/v1/auth/register` creates the account **and signs the user in** — the response already
contains a token pair, so no follow-up login call is needed.

```bash
curl -X POST http://127.0.0.1:8000/api/v1/auth/register \
  -H 'Content-Type: application/json' \
  -d '{
        "email": "ali@example.com",
        "username": "ali",
        "password": "Str0ng!Passw0rd",
        "full_name": "Ali Raza"
      }'
```

### 4.3 Login

`POST /api/v1/auth/login`. The `email` field **also accepts a username** — one input box is enough.
Unknown account and wrong password are reported identically (`401 invalid_credentials`), so the
endpoint cannot be used to enumerate accounts.

### 4.4 Refresh Token

`POST /api/v1/auth/refresh` exchanges a refresh token for a **new pair**. The presented refresh
token is revoked as part of the exchange — refresh tokens are single-use. Store the new pair
immediately; a second call with the old token fails with `401 revoked_token`.

### 4.5 Logout

`POST /api/v1/auth/logout` revokes the access token used to authorise the call, and the refresh
token when one is supplied in the body. Both stop working immediately. Always send the refresh
token so it cannot be replayed:

```json
{ "refresh_token": "eyJhbGciOi..." }
```

### 4.6 Authorization Header

Every protected endpoint expects:

```
Authorization: Bearer <access_token>
```

The scheme is case-insensitive but `Bearer` is conventional. A missing header produces
`401 unauthorized`; a malformed one produces `401 invalid_token`.

### 4.7 Protected routes

| Access level | Meaning | Endpoints |
| --- | --- | --- |
| **Public** | No token needed | `/`, `/api/v1`, `/api/v1/version`, all `/api/v1/health*`, `/api/v1/system/health`, `POST /auth/register`, `POST /auth/login`, `POST /auth/refresh`, `POST /auth/forgot-password`, `POST /auth/reset-password` |
| **Authenticated** | Valid access token; the account may be deactivated | `GET /auth/me`, `GET /users/me`, `GET /users/me/account` |
| **Active** | Valid access token **and** `is_active = true` | Everything else under `/users`, `/chat`, `/search`, `/location`, `/favorites`, `/dashboard` |
| **Superuser** | Active account with `is_superuser = true` | All of `/admin/*`, all of `/system/*` except `GET /system/health`, plus `GET /users`, `GET /users/statistics`, `POST /users/{user_id}/reactivate` |

A deactivated account can still read its own profile (`/users/me`, `/auth/me`) so the UI can show a
"your account is suspended" screen; every other call answers `403 inactive_user`.

### 4.8 Expired tokens

| Situation | Status | `meta.error.code` | What the frontend should do |
| --- | --- | --- | --- |
| Access token past `exp` | `401` | `expired_token` | Refresh once, then retry the original request |
| Refresh token past `exp` | `401` | `expired_token` | Clear tokens, route to `/login` |
| Token revoked by logout / refresh rotation | `401` | `revoked_token` | Clear tokens, route to `/login` |
| Signature or structure invalid | `401` | `invalid_token` | Clear tokens, route to `/login` |
| Account disabled while holding a valid token | `403` | `inactive_user` | Show suspended-account screen |

A ±10 s leeway is applied to `exp`/`nbf` validation, so tiny clock skew between browser and server
does not cause spurious failures.

---

## 5. Request Format

| Aspect | Rule |
| --- | --- |
| Content type | `application/json; charset=utf-8` for every endpoint except the avatar upload, which is `multipart/form-data` |
| Method semantics | `POST` creates or performs an action, `PATCH` partially updates, `PUT` replaces a single flag, `DELETE` removes |
| Unknown body fields | **Silently ignored.** Sending `favorite_type` where the schema says `type` does *not* error — the field is dropped and the default applies. Match field names exactly. |
| `null` vs omitted (PATCH) | Omitting a field leaves it untouched; sending `null` **clears** it |
| Strings | Leading/trailing whitespace is stripped, inner whitespace collapsed, Unicode normalised to NFKC, control characters removed. Markup like `<script>` is stripped from user-supplied titles and metadata. |
| Timestamps | ISO-8601 UTC with a `Z` suffix, e.g. `2026-08-03T22:35:19.206952Z`. Send UTC; you will receive UTC. |
| UUIDs | Canonical hyphenated lower-case form |
| Coordinates | Decimal degrees; latitude `-90…90`, longitude `-180…180` |
| Compression | Responses ≥ 500 bytes are gzip-encoded when the client advertises it |

### Request headers

| Header | Required | Notes |
| --- | --- | --- |
| `Authorization` | On protected routes | `Bearer <access_token>` |
| `Content-Type` | On requests with a body | `application/json`, or `multipart/form-data` for uploads |
| `Accept` | No | `application/json`; use `text/event-stream` for streaming routes |
| `X-Request-ID` | No | If supplied it is echoed back and used as the correlation id in server logs |
| `X-Correlation-ID` | No | Alternative correlation header, treated the same way |

---

## 6. Response Format

**Every** successful response uses the same envelope:

```json
{
  "success": true,
  "message": "Favourites retrieved.",
  "data": { },
  "meta": { "request_id": "dca006b8-eca0-4d2d-9bac-c7cf72c2e696" }
}
```

| Field | Type | Notes |
| --- | --- | --- |
| `success` | `boolean` | `true` on success, `false` on error |
| `message` | `string` | Human-readable, safe to show in a toast |
| `data` | `T \| T[] \| null` | The payload. `null` for actions with nothing to return |
| `meta` | `object` | Always contains `request_id`; contains `pagination` on list endpoints |

### Response headers

| Header | Present on | Meaning |
| --- | --- | --- |
| `X-Request-ID` | Every response | Correlation id, also in `meta.request_id` |
| `X-Process-Time-Ms` | Every response | Server-side handling time |
| `X-API-Version` | Every response | Application version, e.g. `1.0.0` |
| `X-RateLimit-Limit` | Rate-limited routes | Requests allowed in the current window |
| `X-RateLimit-Remaining` | Rate-limited routes | Requests left in the current window |
| `X-RateLimit-Reset` | Rate-limited routes | Seconds until the window rolls |
| `Retry-After` | `429` responses | Seconds to wait before retrying |
| `X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`, `Cross-Origin-Opener-Policy`, `Cross-Origin-Resource-Policy`, `Permissions-Policy` | Every response | Security hardening |
| `Strict-Transport-Security` | Production only | HSTS |

All of `X-Request-ID`, `X-Process-Time-Ms`, `X-API-Version`, the three `X-RateLimit-*` headers and
`Retry-After` are declared in `Access-Control-Expose-Headers`, so browser JavaScript can read them
cross-origin.

---

## 7. Error Response Format

```json
{
  "success": false,
  "message": "The requested favourite was not found.",
  "data": null,
  "meta": {
    "request_id": "baba6f38-9e44-404a-a0df-4a87e332f283",
    "error": {
      "code": "not_found",
      "message": "The requested favourite was not found."
    }
  }
}
```

`meta.error.details` appears on validation and password failures as an **array**:

```json
{
  "success": false,
  "message": "Request validation failed.",
  "data": null,
  "meta": {
    "request_id": "426103d7-0d65-4f46-8fbf-33e737bf1d51",
    "error": {
      "code": "validation_error",
      "message": "Request validation failed.",
      "details": [
        { "field": "body.title", "message": "Value error, value must not be blank", "type": "value_error" },
        { "field": "body.external_id", "message": "Field required", "type": "missing" }
      ]
    }
  }
}
```

`field` is a dotted path (`body.title`, `query.page`, `path.user_id`), which maps directly onto a
form-field key. **Branch on `meta.error.code`, never on `message`** — messages are copy and may change.

### Complete error-code catalogue

| Code | Typical status | Meaning |
| --- | --- | --- |
| `bad_request` | 400 | The request is syntactically valid but semantically wrong |
| `validation_error` | 422 | One or more fields failed validation; see `details` |
| `unauthorized` | 401 | No credentials supplied |
| `forbidden` | 403 | Authenticated but not permitted |
| `not_found` | 404 | Resource missing, or owned by another account |
| `conflict` | 409 | Uniqueness violated (email/username already taken) |
| `rate_limited` | 429 | Over the request allowance |
| `unprocessable_entity` | 422 | Well-formed but unacceptable (e.g. `confirm` not set) |
| `internal_error` | 500 | Unhandled server fault |
| `service_unavailable` | 503 | A dependency is down |
| `database_error` | 500 | PostgreSQL failure |
| `cache_error` | 500 | Redis failure that could not be degraded past |
| `external_service_error` | 502 | An upstream provider returned an error |
| `invalid_credentials` | 401 | Wrong email/username or password |
| `user_already_exists` | 409 | Email or username taken |
| `user_not_found` | 404 | No such account |
| `weak_password` | 422 | Password policy failed; see `details` |
| `invalid_token` | 401 | Token malformed or badly signed |
| `expired_token` | 401 | Token past `exp` |
| `revoked_token` | 401 | Token revoked by logout or refresh rotation |
| `inactive_user` | 403 | Account deactivated or closed |
| `invalid_image` | 422 | Upload is not a JPEG/PNG/WEBP by its bytes |
| `file_too_large` | 413 | Upload exceeds 5 MB |
| `search_provider_error` | 502 | Tavily returned an error |
| `search_timeout` | 504 | Tavily did not answer in time |
| `search_rate_limited` | 429 | Tavily rate-limited this deployment |
| `search_unavailable` | 503 | No search provider configured |
| `no_search_results` | 404 | The provider returned nothing usable |
| `geocoding_error` | 502 | Nominatim returned an error |
| `geocoding_timeout` | 504 | Nominatim did not answer in time |
| `geocoding_rate_limited` | 429 | Nominatim rate-limited this deployment |
| `places_error` | 502 | Overpass returned an error |
| `places_timeout` | 504 | Overpass did not answer in time |
| `location_required` | 400 | A nearby search was requested with no coordinates available |
| `location_not_found` | 404 | The address could not be resolved |
| `no_places_found` | 404 | Nothing matched around that point |
| `maps_unavailable` | 503 | Maps providers are not configured |
| `conversation_not_found` | 404 | No such conversation for this account |
| `ai_provider_error` | 502 | Groq returned an error |
| `ai_timeout` | 504 | Groq did not answer in time |
| `ai_rate_limited` | 429 | Groq rate-limited this deployment |
| `ai_unavailable` | 503 | No AI provider configured |
| `too_many_requests` | 429 | Per-account allowance exhausted |
| `duplicate_request` | 409 | An identical request is already in flight |
| `maintenance_failed` | 500 | A housekeeping job failed |

---

## 8. Status Codes

| Status | When it is used |
| --- | --- |
| `200 OK` | Successful read, update, delete or action |
| `201 Created` | Registration, favourite creation, avatar upload |
| `202 Accepted` | Maintenance jobs scheduled in the background |
| `400 Bad Request` | Semantically invalid request — notably `location_required` |
| `401 Unauthorized` | Missing, malformed, expired or revoked token; bad credentials |
| `403 Forbidden` | Role insufficient, or account deactivated |
| `404 Not Found` | Unknown route, unknown resource, or a resource owned by someone else |
| `409 Conflict` | Email/username already registered; duplicate in-flight request |
| `413 Content Too Large` | Upload over 5 MB |
| `422 Unprocessable Content` | Field validation failed, or the password policy was not met |
| `429 Too Many Requests` | Rate limit exceeded — honour `Retry-After` |
| `500 Internal Server Error` | Unexpected fault; `request_id` identifies it in the logs |
| `502 Bad Gateway` | An upstream provider errored |
| `503 Service Unavailable` | A dependency is unavailable, or readiness failed |
| `504 Gateway Timeout` | An upstream provider timed out |

---

## 9. Rate Limits

Two independent limiters run, both fixed-window and backed by Redis. Both apply; the stricter one
wins.

| Limiter | Counted against | Windows | Default allowance | Applies to |
| --- | --- | --- | --- | --- |
| **Per IP address** (middleware) | Client address | minute + hour | **120 / min**, **3000 / hour** | Every non-exempt route |
| **Per account** (route dependency) | Authenticated user id + route template | minute + hour | **20 / min**, **300 / hour** | `/chat/*`, `/search/*`, `/location/*` — the routes that cost an upstream call |

Exempt paths (never limited, so probes and docs stay reachable under load):
`/`, `/favicon.ico`, `/docs`, `/redoc`, `/openapi.json`, `/api/v1/health`, `/api/v1/health/live`,
`/api/v1/health/ready`, `/api/v1/system/health`.

Limits are configured server-side (`RATE_LIMIT_PER_MINUTE`, `RATE_LIMIT_PER_HOUR`,
`RATE_LIMIT_AI_PER_MINUTE`, `RATE_LIMIT_AI_PER_HOUR`) and may differ per deployment — always read
the headers rather than assuming the defaults.

### Reading the headers

```
x-ratelimit-limit: 120
x-ratelimit-remaining: 115
x-ratelimit-reset: 27
```

### A 429 response

```http
HTTP/1.1 429 Too Many Requests
Retry-After: 27
X-RateLimit-Limit: 20
X-RateLimit-Remaining: 0
X-RateLimit-Reset: 27
```

```json
{
  "success": false,
  "message": "You have reached the limit of 20 request(s) per minute. Retry in 27 second(s).",
  "data": null,
  "meta": {
    "request_id": "9c1b...",
    "error": {
      "code": "too_many_requests",
      "message": "You have reached the limit of 20 request(s) per minute. Retry in 27 second(s).",
      "details": { "limit": 20, "window": "minute" }
    }
  }
}
```

**The limiter fails open.** If Redis is unavailable the request is allowed rather than rejected —
so a `429` always means a real limit, never an infrastructure hiccup.

### Duplicate-request guard

`POST /chat` and `POST /search` additionally reject a *byte-identical* request from the same user
while the first one is still running, with `409 duplicate_request`. This prevents a double-tapped
send button from buying two completions and writing the exchange twice. Disable your send button
while a request is in flight and you will never see it.

---

## 10. Pagination

Every list endpoint uses the same page/size scheme.

### Query parameters

| Parameter | Type | Default | Range | Description |
| --- | --- | --- | --- | --- |
| `page` | `integer` | `1` | `≥ 1` | 1-based page number |
| `page_size` | `integer` | `20` | `1…100` | Items per page |
| `sort_by` | `string` | endpoint-specific | see [Sorting](#12-sorting) | Field to sort by |
| `sort_order` | `"asc" \| "desc"` | `"asc"` | — | Sort direction |

### Response shape

`data` is the array; the page counters live in `meta.pagination`:

```json
{
  "success": true,
  "message": "Favourites retrieved.",
  "data": [ { "id": "61557342-...", "title": "Ali Plumbing", "type": "business" } ],
  "meta": {
    "request_id": "dca006b8-eca0-4d2d-9bac-c7cf72c2e696",
    "pagination": {
      "page": 1,
      "page_size": 20,
      "total_items": 1,
      "total_pages": 1,
      "has_next": false,
      "has_previous": false
    }
  }
}
```

| Field | Type | Notes |
| --- | --- | --- |
| `page` | `integer` | Echo of the requested page |
| `page_size` | `integer` | Echo of the requested size |
| `total_items` | `integer` | Total matching rows across all pages |
| `total_pages` | `integer` | `0` when there are no items |
| `has_next` | `boolean` | `page < total_pages` |
| `has_previous` | `boolean` | `page > 1 && total_pages > 0` |

Paginated endpoints: `GET /admin/users`, `GET /users`, `GET /chat/conversations`,
`GET /chat/conversations/{conversation_id}` (paginates the *messages*), `GET /favorites`,
`GET /search/history`, `GET /location/history`.

---

## 11. Filtering

Filters are plain query parameters. **Unknown filter fields are rejected with
`400 bad_request`** — a typo fails loudly rather than silently returning everything.

| Endpoint | Filter | Type | Effect |
| --- | --- | --- | --- |
| `GET /favorites` | `type` | `FavoriteType` | Only that category |
| `GET /chat/conversations` | `archived` | `boolean` | `true` = only archived, `false` = only unarchived, omitted = all |
| `GET /chat/conversations` | `pinned` | `boolean` | Only pinned threads |
| `GET /search/history`, `GET /location/history` | `provider` | `string` (≤50) | Only that upstream's entries |
| `GET /search/history`, `GET /location/history` | `cached` | `boolean` | Only cached / only uncached entries |
| `GET /search/history`, `GET /location/history` | `since` | ISO-8601 datetime | Entries at or after this instant |
| `GET /search/history`, `GET /location/history` | `until` | ISO-8601 datetime | Entries at or before this instant |
| `GET /admin/users`, `GET /users` | `is_active` | `boolean` | Active state |
| `GET /admin/users`, `GET /users` | `is_verified` | `boolean` | Verified state |
| `GET /admin/users`, `GET /users` | `is_superuser` | `boolean` | Privilege |
| `GET /admin/users`, `GET /users` | `include_deleted` | `boolean` (default `false`) | Bring closed accounts into the listing |
| `DELETE /favorites` | `type` + `external_id` | `FavoriteType` + `string` | Un-star one entity by provider id |

Booleans accept `true`/`false` (also `1`/`0`, `yes`/`no`).

---

## 12. Sorting

Pass `sort_by` and `sort_order`. **An unrecognised `sort_by` is ignored** and the endpoint's
default ordering applies — sorting never fails a request.

| Endpoint | Allowed `sort_by` | Default ordering |
| --- | --- | --- |
| `GET /chat/conversations` | `created_at`, `updated_at`, `title`, `last_message_at` | Pinned first, then most recent activity |
| `GET /favorites` | `created_at`, `updated_at`, `title`, `type` | `created_at` descending (newest first) |
| `GET /search/history` | `created_at`, `query`, `search_type`, `duration_ms`, `result_count` | `created_at` descending |
| `GET /location/history` | `created_at`, `query`, `search_type`, `duration_ms`, `result_count` | `created_at` descending |
| `GET /admin/users`, `GET /users` | `created_at`, `updated_at`, `email`, `username`, `last_login`, `deleted_at` | `created_at` descending |
| `GET /chat/conversations/{id}` (messages) | `created_at` | Oldest message first |

---

## 13. Search Parameters

Free-text search on list endpoints uses the parameter `q`. It is case-insensitive, matched as a
substring, and `%` / `_` are escaped so a literal search stays literal.

| Endpoint | `q` matches | Max length |
| --- | --- | --- |
| `GET /favorites` | `title` and `external_id` | 200 |
| `GET /chat/conversations` | `title` | 200 |
| `GET /search/history` | `query` | 200 |
| `GET /location/history` | `query` | 200 |
| `GET /admin/users`, `GET /users` | `email`, `username`, `first_name`, `last_name`, `full_name` | 200 |

`q` composes with filters and pagination:

```
GET /api/v1/favorites?q=plumbing&type=business&page=1&page_size=20&sort_by=title&sort_order=asc
```

> **Not to be confused with** the *AI* search endpoints (`POST /search`, `POST /search/stream`),
> which take a natural-language `message` in the body and answer it — see
> [17.6 Web Search](#176-web-search).

---

## 14. File Uploads

Exactly one endpoint accepts a file: the profile picture.

| Property | Value |
| --- | --- |
| Endpoint | `POST /api/v1/users/me/profile-picture` |
| Content type | `multipart/form-data` |
| Form field name | `file` |
| Accepted types | `image/jpeg` (`.jpg`), `image/png` (`.png`), `image/webp` (`.webp`) |
| Maximum size | **5 MB** (5 242 880 bytes) |
| Response | `201 Created` with `ProfileImageResponse` |

**The declared `Content-Type` is not trusted.** The format is determined from the file's magic
bytes, so renaming `payload.exe` to `avatar.png` is rejected with `422 invalid_image`. Any previous
picture is deleted once the new one is stored. Full example in
[§19 File Upload Integration Guide](#19-file-upload-integration-guide).

---

## 15. Streaming Responses

Two endpoints stream: `POST /api/v1/chat/stream` and `POST /api/v1/search/stream`. Both use
**server-sent events** over `Content-Type: text/event-stream`.

Wire format — one JSON object per `data:` line, frames separated by a blank line, terminated by a
literal sentinel:

```
data: {"event":"start","conversation_id":"...","title":"...","model":"llama-3.3-70b-versatile","created":true,"user_message_id":"..."}

data: {"event":"delta","content":"Database "}

data: {"event":"delta","content":"indexes "}

data: {"event":"done","conversation_id":"...","message_id":"...","model":"llama-3.3-70b-versatile","usage":{"prompt_tokens":42,"completion_tokens":128,"total_tokens":170,"estimated":false},"finish_reason":"stop","latency_ms":1840.2}

data: [DONE]
```

Key points:

- **You cannot use `EventSource`** — it only issues `GET` requests and cannot set an
  `Authorization` header. Use `fetch()` + `ReadableStream`, shown in [§18](#18-streaming-integration-guide).
- **`delta.content` preserves whitespace exactly.** Concatenate fragments verbatim; do not trim.
- **Errors after the stream opens arrive as an `error` event**, not as an HTTP status — the status
  is already `200` by then.
- Lines beginning with `:` are keep-alive comments; ignore them.
- The stream ends with the literal frame `data: [DONE]`.

Full event catalogue in [§18](#18-streaming-integration-guide).

---

## 16. Environment Variables Required by Frontend

The Next.js application needs very little — the backend holds every secret.

| Variable | Required | Example | Purpose |
| --- | --- | --- | --- |
| `NEXT_PUBLIC_API_BASE_URL` | **Yes** | `http://127.0.0.1:8000` | Origin of the backend. Do **not** include `/api/v1`; the client appends it. |
| `NEXT_PUBLIC_API_PREFIX` | No | `/api/v1` | Override only if the backend is deployed with a non-default `API_V1_PREFIX`. |
| `NEXT_PUBLIC_APP_NAME` | No | `Queryly` | Branding; also returned by `GET /api/v1/version`. |
| `NEXT_PUBLIC_ENABLE_STREAMING` | No | `true` | Feature flag to fall back from `/chat/stream` to `/chat`. |
| `NEXT_PUBLIC_REQUEST_TIMEOUT_MS` | No | `30000` | Client-side abort timeout for non-streaming calls. |

```dotenv
# .env.local
NEXT_PUBLIC_API_BASE_URL=http://127.0.0.1:8000
NEXT_PUBLIC_API_PREFIX=/api/v1
NEXT_PUBLIC_APP_NAME=Queryly
NEXT_PUBLIC_ENABLE_STREAMING=true
NEXT_PUBLIC_REQUEST_TIMEOUT_MS=30000
```

**Never put an API key, JWT secret, database URL or provider token in a `NEXT_PUBLIC_*` variable.**
Queryly's provider credentials (Groq, Tavily) live only on the backend; the frontend never talks to
those providers directly.

### CORS

The backend's `CORS_ORIGINS` must list the frontend's origin (e.g. `http://localhost:3000`) for
credentialed requests to work. A wildcard `*` disables credentialed CORS and is refused outright in
production. Allowed methods and request headers are unrestricted; the exposed response headers are
listed in [§6](#6-response-format).

---

## 17. Endpoint Reference

Conventions used in this section:

- **Auth** — `None`, `Token` (any valid token), `Active` (valid token + active account) or
  `Superuser`.
- Routes are shown without the `/api/v1` prefix except where noted; prepend it to every path.
- Every protected endpoint accepts the headers in [§5](#5-request-format) and returns the headers
  in [§6](#6-response-format); they are not repeated per endpoint.
- Every endpoint can additionally return `429` (if rate-limited) and `500`.

---

### 17.1 Service & Meta

#### Service root

| | |
| --- | --- |
| **Method / Route** | `GET /` (no version prefix) |
| **Description** | Service identity, environment and documentation entrypoints. |
| **Auth / Role** | None / — |
| **Parameters** | None |
| **Status codes** | `200` |

**Example request**

```bash
curl http://127.0.0.1:8000/
```

**Example success response**

```json
{
  "success": true,
  "message": "Queryly API is running.",
  "data": {
    "app_name": "Queryly",
    "version": "1.0.0",
    "environment": "development",
    "description": "Queryly — AI-powered search platform API.",
    "docs_url": "/docs",
    "health_url": "/api/v1/health"
  },
  "meta": { "request_id": "66dd2b57-207f-4b5e-9bf1-a7f95a40ca99" }
}
```

**Notes** — `docs_url` is `null` in production, where Swagger UI is disabled. Useful as a
connectivity smoke test on app startup.

---

#### API root

| | |
| --- | --- |
| **Method / Route** | `GET /api/v1` |
| **Description** | Same payload as the service root, scoped to this API version (message: `"Queryly API v1."`). |
| **Auth / Role** | None / — |
| **Parameters** | None |
| **Status codes** | `200` |
| **Response** | `ServiceInfo` |

---

#### Version information

| | |
| --- | --- |
| **Method / Route** | `GET /api/v1/version` |
| **Description** | Application version, served API version and runtime metadata. |
| **Auth / Role** | None / — |
| **Parameters** | None |
| **Status codes** | `200` |
| **Response** | `VersionInfo` |

**Example success response**

```json
{
  "success": true,
  "message": "Version information retrieved.",
  "data": {
    "app_name": "Queryly",
    "version": "1.0.0",
    "api_version": "v1",
    "environment": "development",
    "python_version": "3.13.14"
  },
  "meta": { "request_id": "5a2d7bae-217d-4d05-bf8e-6c89c98b3478" }
}
```

**Notes** — Show `version` in an About dialog; compare it against the build the frontend was
compiled against to detect a stale deployment.

---

### 17.2 Health

All four health endpoints are public and exempt from rate limiting.

#### Aggregate health check

| | |
| --- | --- |
| **Method / Route** | `GET /api/v1/health` |
| **Description** | Health of the application, PostgreSQL and Redis. |
| **Auth / Role** | None / — |
| **Status codes** | `200`, `503` |
| **Response** | `HealthCheck` |

**Example success response**

```json
{
  "success": true,
  "message": "Service is healthy.",
  "data": {
    "status": "healthy",
    "app_name": "Queryly",
    "version": "1.0.0",
    "environment": "development",
    "uptime_seconds": 15.175,
    "timestamp": "2026-08-03T22:24:38.012Z",
    "components": [
      { "name": "application", "status": "healthy", "latency_ms": 0.0, "details": { "environment": "development", "debug": true, "uptime_seconds": 9.987 } },
      { "name": "database", "status": "healthy", "latency_ms": 3305.21, "details": { "host": "…", "pool": { "size": 10, "checkedin": 1, "checkedout": 0, "overflow": -9 } } },
      { "name": "redis", "status": "healthy", "latency_ms": 1763.75, "details": { "host": "…", "reconnects": 0, "version": "8.2.0" } }
    ]
  },
  "meta": { "request_id": "…" }
}
```

**Notes** — `status` is `degraded` when some components fail and `unhealthy` when all of them do.
Returns `503` only when every probed component fails.

---

#### Liveness probe

| | |
| --- | --- |
| **Method / Route** | `GET /api/v1/health/live` |
| **Description** | Cheap probe that answers as long as the process can serve requests. |
| **Auth / Role** | None / — |
| **Status codes** | `200` |
| **Response** | `LivenessCheck` |

```json
{ "success": true, "message": "Service is alive.", "data": { "status": "healthy", "timestamp": "2026-08-03T22:24:38.012Z" }, "meta": { "request_id": "…" } }
```

**Notes** — Touches no dependency. Ideal for a frontend "is the API reachable?" ping.

---

#### Readiness probe

| | |
| --- | --- |
| **Method / Route** | `GET /api/v1/health/ready` |
| **Description** | Verifies every downstream dependency is reachable. |
| **Auth / Role** | None / — |
| **Status codes** | `200`, `503` |
| **Response** | `HealthCheck` |

**Notes** — Returns `503` while **any** component is unhealthy, so traffic is withheld. This is an
orchestrator gate, not a user-facing status page.

---

#### Dependency status

| | |
| --- | --- |
| **Method / Route** | `GET /api/v1/health/dependencies` |
| **Description** | Probes everything the platform depends on and reports configuration, health and latency, split into required and optional. |
| **Auth / Role** | None / — |
| **Status codes** | `200` |
| **Response** | `DependencyReport` |

**Example success response** (abridged, from a live instance)

```json
{
  "success": true,
  "message": "Dependencies are healthy.",
  "data": {
    "status": "healthy",
    "checked_at": "2026-08-03T22:25:17.579813Z",
    "required": [
      { "name": "database", "kind": "datastore", "configured": true, "healthy": true, "latency_ms": 953.26, "endpoint": "…neon.tech", "details": { "pool": { "size": 10, "checkedin": 1, "checkedout": 0, "overflow": -9 } } },
      { "name": "redis", "kind": "datastore", "configured": true, "healthy": true, "latency_ms": 119.33, "endpoint": "…upstash.io", "details": { "pool": { "configured": 20, "in_use": 0, "available": 1, "created": 1 }, "reconnects": 0 } }
    ],
    "optional": [
      { "name": "groq", "kind": "ai", "configured": true, "healthy": true, "latency_ms": 427.81, "endpoint": null, "details": { "configured": true, "model": "llama-3.3-70b-versatile" } },
      { "name": "tavily", "kind": "search", "configured": true, "healthy": true, "latency_ms": 426.58, "endpoint": null, "details": { "configured": true, "provider": "tavily" } },
      { "name": "nominatim", "kind": "maps", "configured": true, "healthy": true, "latency_ms": 140.17, "endpoint": null, "details": { "configured": true, "provider": "nominatim" } },
      { "name": "overpass", "kind": "maps", "configured": true, "healthy": true, "latency_ms": 1214.3, "endpoint": null, "details": { "configured": true, "provider": "overpass" } }
    ]
  },
  "meta": { "request_id": "…" }
}
```

**Notes** — **Use this at app startup to decide which features to show.** A deployment without a
Tavily key reports `tavily.configured = false`; hide the web-search UI rather than letting the user
hit a `503`. Unconfigured providers are never probed, so this call stays fast. `required` failures
mean the whole API is degraded; `optional` failures degrade one feature.

---

### 17.3 Authentication

#### Register an account

| | |
| --- | --- |
| **Method / Route** | `POST /api/v1/auth/register` |
| **Description** | Creates an account and signs the new user in. |
| **Auth / Role** | None / — |
| **Headers** | `Content-Type: application/json` |
| **Request body** | `RegisterRequest` |
| **Status codes** | `201`, `409`, `422` |
| **Response** | `AuthenticatedResponse` |

**Request body**

| Field | Type | Required | Validation |
| --- | --- | --- | --- |
| `email` | `string` | Yes | Valid email address, ≤ 320 chars, stored lower-cased, must be unused |
| `username` | `string` | Yes | 3–50 chars, pattern `^[a-zA-Z0-9][a-zA-Z0-9._-]*$`, must be unused |
| `password` | `string` | Yes | 8–128 chars; ≥1 uppercase, ≥1 lowercase, ≥1 digit, ≥1 special; no leading/trailing whitespace; not a commonly used password |
| `full_name` | `string \| null` | No | 1–120 chars |

**Example request**

```bash
curl -X POST http://127.0.0.1:8000/api/v1/auth/register \
  -H 'Content-Type: application/json' \
  -d '{"email":"ali@example.com","username":"ali","password":"Str0ng!Passw0rd","full_name":"Ali Raza"}'
```

**Example success response** (`201`)

```json
{
  "success": true,
  "message": "Account created successfully.",
  "data": {
    "access_token": "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9…",
    "refresh_token": "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9…",
    "token_type": "bearer",
    "expires_in": 1800,
    "refresh_expires_in": 2592000,
    "user": {
      "id": "fecc2c80-888d-4cc7-81a7-0757f6b1d7b3",
      "email": "ali@example.com",
      "username": "ali",
      "full_name": "Ali Raza",
      "is_active": true,
      "is_verified": false,
      "is_superuser": false,
      "last_login": null,
      "created_at": "2026-08-03T22:34:30.016163Z",
      "updated_at": "2026-08-03T22:34:30.016175Z"
    }
  },
  "meta": { "request_id": "…" }
}
```

**Example error response** (`409`)

```json
{
  "success": false,
  "message": "An account with this email address already exists.",
  "data": null,
  "meta": { "request_id": "…", "error": { "code": "user_already_exists", "message": "An account with this email address already exists." } }
}
```

**Example error response** (`422`, weak password)

```json
{
  "success": false,
  "message": "The password does not meet the security requirements.",
  "data": null,
  "meta": {
    "request_id": "…",
    "error": {
      "code": "weak_password",
      "message": "The password does not meet the security requirements.",
      "details": [
        { "field": "password", "message": "Must contain an uppercase letter.", "type": "weak_password" },
        { "field": "password", "message": "Must contain a special character.", "type": "weak_password" }
      ]
    }
  }
}
```

**Notes** — Store both tokens immediately; no separate login call is needed. `is_verified` starts
`false`; email verification is not part of v1 and does not block usage. Validate the password in the
browser against the same rules to avoid a round-trip.

---

#### Sign in

| | |
| --- | --- |
| **Method / Route** | `POST /api/v1/auth/login` |
| **Description** | Verifies credentials and returns an access/refresh pair. |
| **Auth / Role** | None / — |
| **Request body** | `LoginRequest` |
| **Status codes** | `200`, `401`, `403`, `422` |
| **Response** | `AuthenticatedResponse` |

**Request body**

| Field | Type | Required | Validation |
| --- | --- | --- | --- |
| `email` | `string` | Yes | 3–320 chars. **Accepts an email address or a username.** |
| `password` | `string` | Yes | 1–1024 chars |

**Example request**

```bash
curl -X POST http://127.0.0.1:8000/api/v1/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"email":"ali@example.com","password":"Str0ng!Passw0rd"}'
```

**Example error response** (`401`)

```json
{
  "success": false,
  "message": "Incorrect email or password.",
  "data": null,
  "meta": { "request_id": "f31dd22e-641d-49f1-a263-c470034022fb", "error": { "code": "invalid_credentials", "message": "Incorrect email or password." } }
}
```

**Notes** — Unknown account and wrong password are indistinguishable by design. `403 inactive_user`
means the account exists but is suspended or closed. `last_login` is stamped on success.

---

#### Refresh the token pair

| | |
| --- | --- |
| **Method / Route** | `POST /api/v1/auth/refresh` |
| **Description** | Exchanges a refresh token for a new pair. |
| **Auth / Role** | None (the refresh token *is* the credential) / — |
| **Request body** | `RefreshTokenRequest` — `{ "refresh_token": "…" }` (required, min length 1) |
| **Status codes** | `200`, `401`, `403`, `422` |
| **Response** | `TokenResponse` |

**Example success response**

```json
{
  "success": true,
  "message": "Token refreshed successfully.",
  "data": {
    "access_token": "eyJ…",
    "refresh_token": "eyJ…",
    "token_type": "bearer",
    "expires_in": 1800,
    "refresh_expires_in": 2592000
  },
  "meta": { "request_id": "…" }
}
```

**Notes** — **Refresh tokens rotate.** The presented token is revoked; persist the new pair before
issuing another request. Concurrent refreshes race — serialise them behind a single in-flight
promise (see [§21.2](#212-token-refresh-flow)).

---

#### Sign out

| | |
| --- | --- |
| **Method / Route** | `POST /api/v1/auth/logout` |
| **Description** | Revokes the access token used for the call, and the refresh token when supplied. |
| **Auth / Role** | Token / — |
| **Request body** | `LogoutRequest` — `{ "refresh_token": "…" \| null }` (body required, field optional) |
| **Status codes** | `200`, `401`, `422` |
| **Response** | `OperationResult` |

```json
{ "success": true, "message": "Signed out successfully.", "data": { "detail": "Signed out successfully." }, "meta": { "request_id": "…" } }
```

**Notes** — Send an empty object `{}` if you have no refresh token to revoke, but prefer sending it.
Clear local storage regardless of the response — a failed logout must not trap the user.

---

#### Get the current user

| | |
| --- | --- |
| **Method / Route** | `GET /api/v1/auth/me` |
| **Description** | Returns the account the access token was issued for. |
| **Auth / Role** | Token / — |
| **Status codes** | `200`, `401` |
| **Response** | `CurrentUserResponse` |

**Notes** — Works for a deactivated account, so the UI can render a suspended-account screen. For
the full profile (bio, avatar, locale) use `GET /users/me`.

---

#### Change the current password

| | |
| --- | --- |
| **Method / Route** | `POST /api/v1/auth/change-password` |
| **Description** | Replaces the password after verifying the current one. |
| **Auth / Role** | Active / — |
| **Request body** | `ChangePasswordRequest` |
| **Status codes** | `200`, `401`, `403`, `422` |
| **Response** | `OperationResult` |

| Field | Type | Required | Validation |
| --- | --- | --- | --- |
| `current_password` | `string` | Yes | 1–1024 chars |
| `new_password` | `string` | Yes | Same policy as registration (8–128, four character classes) |

**Notes** — `401 invalid_credentials` means the current password was wrong; `422 weak_password`
means the new one failed policy. Prompt the user to sign in again on other devices.

---

#### Request a password reset

| | |
| --- | --- |
| **Method / Route** | `POST /api/v1/auth/forgot-password` |
| **Description** | Issues a single-use reset token for a registered address. |
| **Auth / Role** | None / — |
| **Request body** | `ForgotPasswordRequest` — `{ "email": "…" }` (valid email, ≤ 320 chars) |
| **Status codes** | `200`, `422` |
| **Response** | `PasswordResetIssued` |

```json
{
  "success": true,
  "message": "If the address is registered, a reset link has been sent.",
  "data": { "email_sent": true, "expires_in": 1800, "reset_token": "…" },
  "meta": { "request_id": "…" }
}
```

**Notes** — The response is **identical whether or not the address exists**, so the endpoint cannot
enumerate accounts. `reset_token` is included **only outside production** (no mail transport is
configured yet); in production it is `null` and the token is delivered by email. Issuing a new token
invalidates any outstanding one for that account.

---

#### Reset a password

| | |
| --- | --- |
| **Method / Route** | `POST /api/v1/auth/reset-password` |
| **Description** | Completes a reset using the token from `/auth/forgot-password`. |
| **Auth / Role** | None / — |
| **Request body** | `ResetPasswordRequest` |
| **Status codes** | `200`, `401`, `403`, `422` |
| **Response** | `OperationResult` |

| Field | Type | Required | Validation |
| --- | --- | --- | --- |
| `token` | `string` | Yes | Min length 1; single-use; expires (default 30 min) |
| `new_password` | `string` | Yes | Same policy as registration |

**Notes** — `401 invalid_token` / `401 expired_token` mean the link is stale; send the user back to
"forgot password".

---

### 17.4 Users

#### Get my profile

| | |
| --- | --- |
| **Method / Route** | `GET /api/v1/users/me` |
| **Description** | Full profile of the signed-in account. |
| **Auth / Role** | Token / — |
| **Status codes** | `200`, `401` |
| **Response** | `UserResponse` |

**Example success response** (live capture)

```json
{
  "success": true,
  "message": "Profile retrieved.",
  "data": {
    "id": "fecc2c80-888d-4cc7-81a7-0757f6b1d7b3",
    "created_at": "2026-08-03T22:34:30.016163Z",
    "updated_at": "2026-08-03T22:34:30.016175Z",
    "email": "ali@example.com",
    "username": "ali",
    "full_name": "Ali Raza",
    "first_name": null,
    "last_name": null,
    "display_name": "Ali Raza",
    "bio": null,
    "profile_picture_url": null,
    "country": null,
    "city": null,
    "timezone": "UTC",
    "language": "en",
    "is_active": true,
    "is_verified": false,
    "is_superuser": false,
    "last_login": null,
    "deleted_at": null
  },
  "meta": { "request_id": "…" }
}
```

**Notes** — Readable by a deactivated account (unlike the rest of `/users`). `display_name` is
derived server-side — prefer it over composing names in the UI.

---

#### Update my profile

| | |
| --- | --- |
| **Method / Route** | `PATCH /api/v1/users/me` |
| **Description** | Partial update; only fields present in the body are written. |
| **Auth / Role** | Active / — |
| **Request body** | `UpdateUserRequest` |
| **Status codes** | `200`, `401`, `403`, `409`, `422` |
| **Response** | `UserResponse` |

| Field | Type | Validation |
| --- | --- | --- |
| `first_name` | `string \| null` | 1–60 chars |
| `last_name` | `string \| null` | 1–60 chars |
| `bio` | `string \| null` | ≤ 500 chars |
| `country` | `string \| null` | ISO 3166-1 alpha-2 code |
| `city` | `string \| null` | 1–100 chars |
| `timezone` | `string \| null` | IANA timezone name, 1–64 chars |
| `language` | `string \| null` | ≤ 10 chars, e.g. `en`, `ur-PK` |
| `username` | `string \| null` | 3–50 chars, must be unused |
| `email` | `string \| null` | Valid address, ≤ 320 chars, must be unused |

**Example request**

```bash
curl -X PATCH http://127.0.0.1:8000/api/v1/users/me \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"first_name":"Mubashir","last_name":"Gul","bio":"Building Queryly.","city":"Karachi","country":"PK","timezone":"Asia/Karachi","language":"en"}'
```

**Example error response** (`409`)

```json
{ "success": false, "message": "This username is already taken.", "data": null,
  "meta": { "request_id": "…", "error": { "code": "user_already_exists", "message": "This username is already taken." } } }
```

**Notes** — **Omitting a field leaves it untouched; sending `null` clears it.** Changing the email
address resets `is_verified` to `false`.

---

#### Get my account information

| | |
| --- | --- |
| **Method / Route** | `GET /api/v1/users/me/account` |
| **Description** | Account status and preferences, without profile content. |
| **Auth / Role** | Token / — |
| **Status codes** | `200`, `401` |
| **Response** | `AccountInfoResponse` |

```json
{
  "success": true,
  "message": "Account information retrieved.",
  "data": {
    "id": "fecc2c80-888d-4cc7-81a7-0757f6b1d7b3",
    "email": "ali@example.com",
    "username": "ali",
    "is_active": true,
    "is_verified": false,
    "is_superuser": false,
    "is_deleted": false,
    "timezone": "UTC",
    "language": "en",
    "has_profile_picture": false,
    "last_login": null,
    "created_at": "2026-08-03T22:34:30.016163Z",
    "updated_at": "2026-08-03T22:34:30.016175Z",
    "deleted_at": null
  },
  "meta": { "request_id": "…" }
}
```

**Notes** — This is the settings-page payload. `is_superuser` decides whether to render the admin
navigation.

---

#### Upload my profile picture

| | |
| --- | --- |
| **Method / Route** | `POST /api/v1/users/me/profile-picture` |
| **Description** | Stores a profile picture for the signed-in account. |
| **Auth / Role** | Active / — |
| **Headers** | `Content-Type: multipart/form-data` (set automatically by `FormData`) |
| **Request body** | Form field `file` — the image |
| **Status codes** | `201`, `401`, `403`, `413`, `422` |
| **Response** | `ProfileImageResponse` |

**Validation** — JPEG, PNG or WEBP, ≤ 5 MB, format determined from the file's magic bytes.

```json
{
  "success": true,
  "message": "Profile picture uploaded successfully.",
  "data": {
    "profile_picture_url": "/media/profiles/fecc2c80-…/avatar.png",
    "content_type": "image/png",
    "size_bytes": 184320,
    "uploaded_at": "2026-08-03T22:40:11.204Z"
  },
  "meta": { "request_id": "…" }
}
```

**Example error response** (`413`)

```json
{ "success": false, "message": "The image must be at most 5.0 MB.", "data": null,
  "meta": { "request_id": "…", "error": { "code": "file_too_large", "message": "The image must be at most 5.0 MB.", "details": { "max_size_bytes": 5242880 } } } }
```

**Notes** — `profile_picture_url` may be relative (local storage, served under `/media`) or absolute
(object storage). Resolve relative URLs against the API base URL. The previous picture is deleted
automatically. See [§19](#19-file-upload-integration-guide) for a `FormData` example.

---

#### Remove my profile picture

| | |
| --- | --- |
| **Method / Route** | `DELETE /api/v1/users/me/profile-picture` |
| **Description** | Detaches and deletes the profile picture. |
| **Auth / Role** | Active / — |
| **Status codes** | `200`, `401`, `403` |
| **Response** | `UserResponse` (with `profile_picture_url: null`) |

---

#### Deactivate my account

| | |
| --- | --- |
| **Method / Route** | `POST /api/v1/users/me/deactivate` |
| **Description** | Suspends the account without closing it. |
| **Auth / Role** | Active / — |
| **Status codes** | `200`, `401`, `403` |
| **Response** | `OperationResult` |

**Notes** — `is_active` becomes `false`, `deleted_at` stays `null`, and the caller's tokens are
revoked. Sign-in is refused until an administrator reactivates the account
(`POST /users/{user_id}/reactivate`). Warn the user that they cannot undo this themselves.

---

#### Close my account

| | |
| --- | --- |
| **Method / Route** | `DELETE /api/v1/users/me` |
| **Description** | Closes the signed-in account (soft delete). |
| **Auth / Role** | Active / — |
| **Request body** | `DeleteAccountRequest` |
| **Status codes** | `200`, `401`, `403`, `422` |
| **Response** | `OperationResult` |

| Field | Type | Required | Validation |
| --- | --- | --- | --- |
| `password` | `string` | Yes | 8–128 chars; the account's current password |
| `confirm` | `boolean` | Yes in practice | Must be `true`; defaults to `false`, which fails with `422` |
| `reason` | `string \| null` | No | ≤ 500 chars of feedback |

**Example request**

```bash
curl -X DELETE http://127.0.0.1:8000/api/v1/users/me \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"password":"Str0ng!Passw0rd","confirm":true,"reason":"Trying something else"}'
```

**Example success response**

```json
{ "success": true, "message": "Account closed successfully.", "data": { "detail": "Account closed successfully." }, "meta": { "request_id": "fd59ad30-da93-4052-ad54-cbdffb0cc988" } }
```

**Notes** — **Soft delete**: `is_active` becomes `false` and `deleted_at` is stamped; conversations,
searches and bookmarks are retained. Tokens are revoked immediately — clear local state and route
to the landing page. Omitting `confirm` is the most common integration bug here.

---

#### Get a public profile

| | |
| --- | --- |
| **Method / Route** | `GET /api/v1/users/{user_id}` |
| **Description** | What one signed-in user may see about another. |
| **Auth / Role** | Active / — |
| **Path parameters** | `user_id` — `UUID`, required |
| **Status codes** | `200`, `401`, `404`, `422` |
| **Response** | `PublicUserResponse` |

```json
{
  "success": true,
  "message": "Profile retrieved.",
  "data": {
    "username": "ali",
    "display_name": "Ali Raza",
    "bio": "Building Queryly.",
    "profile_picture_url": "/media/profiles/…/avatar.png",
    "country": "PK",
    "city": "Karachi",
    "member_since": "2026-08-03T22:34:30.016163Z"
  },
  "meta": { "request_id": "…" }
}
```

**Notes** — Email address, account flags, audit timestamps and internal identifiers are withheld.
Closed and deactivated accounts answer `404`.

---

#### Search accounts (admin)

| | |
| --- | --- |
| **Method / Route** | `GET /api/v1/users` |
| **Description** | Lists accounts with pagination, filtering and sorting. |
| **Auth / Role** | Superuser / **superuser** |
| **Status codes** | `200`, `401`, `403`, `422` |
| **Response** | `UserResponse[]` + `meta.pagination` |

**Query parameters**

| Parameter | Type | Default | Description |
| --- | --- | --- | --- |
| `q` | `string` (≤200) | — | Matches email, username and name columns, case-insensitively |
| `is_active` | `boolean` | — | Filter by active state |
| `is_verified` | `boolean` | — | Filter by verified state |
| `is_superuser` | `boolean` | — | Filter by privilege |
| `include_deleted` | `boolean` | `false` | Include closed accounts |
| `page` | `integer` | `1` | 1-based page |
| `page_size` | `integer` | `20` | 1–100 |
| `sort_by` | `string` | `created_at` | `created_at`, `updated_at`, `email`, `username`, `last_login`, `deleted_at` |
| `sort_order` | `asc \| desc` | `asc` | Direction |

**Notes** — Functionally overlaps `GET /admin/users`; prefer the `/admin` route in new admin UI so
all administration lives under one prefix.

---

#### Account statistics (admin)

| | |
| --- | --- |
| **Method / Route** | `GET /api/v1/users/statistics` |
| **Description** | How many accounts are active, inactive and closed. |
| **Auth / Role** | Superuser / **superuser** |
| **Status codes** | `200`, `401`, `403` |
| **Response** | `Record<string, number>` |

**Notes** — For a fuller breakdown (verified, superusers) use `GET /admin/users/statistics`, which
returns a typed `UserStatistics`.

---

#### Reactivate an account (admin)

| | |
| --- | --- |
| **Method / Route** | `POST /api/v1/users/{user_id}/reactivate` |
| **Description** | Reopens a deactivated or closed account. |
| **Auth / Role** | Superuser / **superuser** |
| **Path parameters** | `user_id` — `UUID`, required |
| **Status codes** | `200`, `401`, `403`, `404`, `422` |
| **Response** | `UserResponse` |

**Notes** — `is_active` becomes `true` and `deleted_at` is cleared. Equivalent to
`POST /admin/users/{user_id}/enable`, which returns the richer `AdminActionResult`.

---

### 17.5 AI Chat

All `/chat` routes are **Active** and carry the tighter per-account allowance
(**20/min, 300/hour** by default).

Conversations are created implicitly: there is **no `POST /chat/conversations`**. Send a message
with no `conversation_id` and a conversation is created, titled from the message, and returned.

#### Send a message

| | |
| --- | --- |
| **Method / Route** | `POST /api/v1/chat` |
| **Description** | Sends a message to the assistant and waits for the complete reply. |
| **Auth / Role** | Active / — |
| **Request body** | `ChatRequest` |
| **Status codes** | `200`, `401`, `404`, `409`, `422`, `429`, `502`, `503`, `504` |
| **Response** | `ChatResponse` |

**Request body**

| Field | Type | Required | Validation |
| --- | --- | --- | --- |
| `message` | `string` | Yes | Min length 1 |
| `conversation_id` | `UUID \| null` | No | Omit to start a new conversation |
| `model` | `string \| null` | No | ≤ 100 chars; overrides the configured model |
| `temperature` | `number \| null` | No | `0.0…2.0` |
| `max_tokens` | `integer \| null` | No | `> 0`, ≤ 32768 |
| `title` | `string \| null` | No | 1–255 chars; only used when creating a conversation |

**Example request**

```bash
curl -X POST http://127.0.0.1:8000/api/v1/chat \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"message":"Explain database indexes in two sentences."}'
```

**Example success response**

```json
{
  "success": true,
  "message": "Reply generated.",
  "data": {
    "conversation_id": "6f1c9a2e-1f4b-4a2c-9c3d-8b7a5e2f1d90",
    "title": "Explain database indexes",
    "message": {
      "id": "b3f2…", "created_at": "2026-08-03T22:41:02.113Z", "updated_at": "2026-08-03T22:41:02.113Z",
      "conversation_id": "6f1c9a2e-1f4b-4a2c-9c3d-8b7a5e2f1d90",
      "role": "assistant",
      "content": "An index is a sorted structure…",
      "token_count": 128
    },
    "user_message": {
      "id": "a1c0…", "created_at": "2026-08-03T22:41:00.902Z", "updated_at": "2026-08-03T22:41:00.902Z",
      "conversation_id": "6f1c9a2e-1f4b-4a2c-9c3d-8b7a5e2f1d90",
      "role": "user",
      "content": "Explain database indexes in two sentences.",
      "token_count": 9
    },
    "model": "llama-3.3-70b-versatile",
    "usage": { "prompt_tokens": 42, "completion_tokens": 128, "total_tokens": 170, "estimated": false },
    "finish_reason": "stop",
    "latency_ms": 1840.2,
    "created": true
  },
  "meta": { "request_id": "…" }
}
```

**Example error response** (`409`, double-tap)

```json
{ "success": false, "message": "An identical request is already being processed. Wait for it to finish before retrying.", "data": null,
  "meta": { "request_id": "…", "error": { "code": "duplicate_request", "message": "An identical request is already being processed. Wait for it to finish before retrying." } } }
```

**Notes** — Both messages are persisted before the response returns. `created` tells you whether to
insert a new thread into the sidebar or update an existing one. `usage.estimated` is `true` when the
provider reported no usage and the count was approximated. A `conversation_id` belonging to another
account answers `404 conversation_not_found`.

---

#### Send a message and stream the reply

| | |
| --- | --- |
| **Method / Route** | `POST /api/v1/chat/stream` |
| **Description** | Same as `POST /chat`, but the reply arrives token by token as server-sent events. |
| **Auth / Role** | Active / — |
| **Headers** | `Content-Type: application/json`, `Accept: text/event-stream` |
| **Request body** | `ChatRequest` (identical to `POST /chat`) |
| **Status codes** | `200` (`text/event-stream`), `401`, `404`, `422`, `429`, `502`, `503`, `504` |
| **Response** | SSE stream — `start`, `delta`*, `done` \| `error`, then `data: [DONE]` |

**Events**

| `event` | Fields | When |
| --- | --- | --- |
| `start` | `conversation_id`, `title`, `model`, `created`, `user_message_id` | Once, before any token. The user's message is already persisted. |
| `delta` | `content` | Repeatedly. Append verbatim — whitespace is significant. |
| `done` | `conversation_id`, `message_id`, `model`, `usage`, `finish_reason`, `latency_ms` | Once, terminal, on success. |
| `error` | `code`, `message` | Once, terminal, on failure after the stream opened. |

**Notes** — Errors that occur *before* the first byte still surface as ordinary HTTP statuses
(`401`, `429`, `503`). Once `200` has been sent, failures arrive as an `error` event.
Aborting the request (`AbortController`) cancels generation server-side; the partial reply is not
persisted. Full JavaScript in [§18](#18-streaming-integration-guide).

---

#### List my conversations

| | |
| --- | --- |
| **Method / Route** | `GET /api/v1/chat/conversations` |
| **Description** | The user's conversations, most recently active first. |
| **Auth / Role** | Active / — |
| **Status codes** | `200`, `401`, `422` |
| **Response** | `ConversationResponse[]` + `meta.pagination` |

**Query parameters**

| Parameter | Type | Default | Description |
| --- | --- | --- | --- |
| `q` | `string` (≤200) | — | Free-text title search |
| `archived` | `boolean` | — | `true` = only archived, `false` = only unarchived, omitted = all |
| `pinned` | `boolean` | — | Only pinned threads |
| `page` | `integer` | `1` | 1-based page |
| `page_size` | `integer` | `20` | 1–100 |
| `sort_by` | `string` | activity | `created_at`, `updated_at`, `title`, `last_message_at` |
| `sort_order` | `asc \| desc` | `asc` | Direction |

**Example success response**

```json
{
  "success": true,
  "message": "Conversations retrieved.",
  "data": [
    {
      "id": "6f1c9a2e-1f4b-4a2c-9c3d-8b7a5e2f1d90",
      "created_at": "2026-08-03T22:41:00.900Z",
      "updated_at": "2026-08-03T22:41:02.113Z",
      "user_id": "fecc2c80-888d-4cc7-81a7-0757f6b1d7b3",
      "title": "Explain database indexes",
      "model": "llama-3.3-70b-versatile",
      "message_count": 2,
      "usage": { "prompt_tokens": 42, "completion_tokens": 128, "total_tokens": 170, "estimated": false },
      "last_message_at": "2026-08-03T22:41:02.113Z",
      "is_pinned": false,
      "is_archived": false,
      "archived_at": null
    }
  ],
  "meta": {
    "request_id": "…",
    "pagination": { "page": 1, "page_size": 20, "total_items": 1, "total_pages": 1, "has_next": false, "has_previous": false }
  }
}
```

**Notes** — The **default ordering puts pinned threads first**, then most recent activity; passing
`sort_by` overrides that entirely. Archived threads are included unless you filter them out — for a
typical sidebar, request `?archived=false`.

---

#### Get a conversation

| | |
| --- | --- |
| **Method / Route** | `GET /api/v1/chat/conversations/{conversation_id}` |
| **Description** | A conversation with a page of its transcript, oldest message first. |
| **Auth / Role** | Active / — |
| **Path parameters** | `conversation_id` — `UUID`, required |
| **Query parameters** | `page`, `page_size`, `sort_by`, `sort_order` — paginate the **messages** |
| **Status codes** | `200`, `401`, `404`, `422` |
| **Response** | `ConversationDetailResponse` + `meta.pagination` (over messages) |

**Notes** — A conversation owned by another account answers `404`. For an infinite-scroll
transcript, request the last page first (`page = total_pages`) and walk backwards.

---

#### Rename a conversation

| | |
| --- | --- |
| **Method / Route** | `PATCH /api/v1/chat/conversations/{conversation_id}` |
| **Description** | Gives a conversation a new title. |
| **Auth / Role** | Active / — |
| **Path parameters** | `conversation_id` — `UUID`, required |
| **Request body** | `RenameConversationRequest` — `{ "title": "…" }`, 1–255 chars, required |
| **Status codes** | `200`, `401`, `404`, `422` |
| **Response** | `ConversationResponse` (message: `"Conversation renamed."`) |

---

#### Pin or unpin a conversation

| | |
| --- | --- |
| **Method / Route** | `PUT /api/v1/chat/conversations/{conversation_id}/pin` |
| **Description** | Pins the thread above everything else in the listing, or unpins it. |
| **Auth / Role** | Active / — |
| **Path parameters** | `conversation_id` — `UUID`, required |
| **Request body** | `ConversationStateRequest` — `{ "pinned": true }` (**required boolean**) |
| **Status codes** | `200`, `401`, `404`, `422` |
| **Response** | `ConversationResponse` (message: `"Conversation pinned."` / `"Conversation unpinned."`) |

**Example request**

```bash
curl -X PUT http://127.0.0.1:8000/api/v1/chat/conversations/$ID/pin \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"pinned":true}'
```

**Notes** — The body field is `pinned`, not `is_pinned` (the *response* field is `is_pinned`).
Archiving a thread unpins it.

---

#### Archive a conversation

| | |
| --- | --- |
| **Method / Route** | `POST /api/v1/chat/conversations/{conversation_id}/archive` |
| **Description** | Hides a finished conversation from the default listing without deleting it. |
| **Auth / Role** | Active / — |
| **Path parameters** | `conversation_id` — `UUID`, required |
| **Request body** | None |
| **Status codes** | `200`, `401`, `404`, `422` |
| **Response** | `ConversationResponse` with `is_archived: true`, `archived_at` stamped, `is_pinned: false` |

**Notes** — **Archiving also unpins.** Pass `archived=true` to `GET /chat/conversations` to list
archived threads.

---

#### Restore an archived conversation

| | |
| --- | --- |
| **Method / Route** | `POST /api/v1/chat/conversations/{conversation_id}/restore` |
| **Description** | Returns an archived conversation to the default listing. |
| **Auth / Role** | Active / — |
| **Path parameters** | `conversation_id` — `UUID`, required |
| **Status codes** | `200`, `401`, `404`, `422` |
| **Response** | `ConversationResponse` with `is_archived: false`, `archived_at: null` |

**Notes** — Restoring does **not** restore a previous pinned state; pin again explicitly if needed.

---

#### Delete a conversation

| | |
| --- | --- |
| **Method / Route** | `DELETE /api/v1/chat/conversations/{conversation_id}` |
| **Description** | Deletes a conversation and, by cascade, every message in it. |
| **Auth / Role** | Active / — |
| **Path parameters** | `conversation_id` — `UUID`, required |
| **Status codes** | `200`, `401`, `404`, `422` |
| **Response** | `DeletionResult` — `{ "deleted": 1 }` |

**Notes** — Irreversible, unlike archiving. Offer archive as the default action and delete behind a
confirmation.

---

#### Delete all my conversations

| | |
| --- | --- |
| **Method / Route** | `DELETE /api/v1/chat/conversations` |
| **Description** | Deletes every conversation the user owns, and every message in them. |
| **Auth / Role** | Active / — |
| **Status codes** | `200`, `401` |
| **Response** | `DeletionResult` — message `"Deleted N conversation(s)."` |

**Notes** — Cannot be undone. Require a typed confirmation in the UI.

---

#### My chat usage

| | |
| --- | --- |
| **Method / Route** | `GET /api/v1/chat/conversations/statistics` |
| **Description** | Conversation, message and token counts for the signed-in user. |
| **Auth / Role** | Active / — |
| **Status codes** | `200`, `401` |
| **Response** | `ConversationStats` |

```json
{
  "success": true,
  "message": "Chat statistics retrieved.",
  "data": {
    "conversations": 12,
    "messages": 148,
    "total_tokens": 51230,
    "by_role": { "user": 74, "assistant": 74 },
    "archived": 3,
    "pinned": 2
  },
  "meta": { "request_id": "…" }
}
```

**Notes** — The route is matched before `/{conversation_id}`, so `statistics` is never treated as an
id.

---

### 17.6 Web Search

All `/search` routes are **Active** and carry the tighter per-account allowance.

#### Ask a question, searched only if needed

| | |
| --- | --- |
| **Method / Route** | `POST /api/v1/search` |
| **Description** | The assistant decides for itself whether the question needs the live web, searches when it does, and answers from ranked sources. |
| **Auth / Role** | Active / — |
| **Request body** | `SearchRequest` |
| **Status codes** | `200`, `401`, `404`, `409`, `422`, `429`, `502`, `503`, `504` |
| **Response** | `SearchResponse` |

**Request body**

| Field | Type | Required | Validation |
| --- | --- | --- | --- |
| `message` | `string` | Yes | 1–500 chars |
| `conversation_id` | `UUID \| null` | No | Continue an existing thread |
| `force_search` | `boolean` | No (`false`) | Search without asking the classifier |
| `search_enabled` | `boolean` | No (`true`) | `false` answers without ever searching |
| `places_enabled` | `boolean` | No (`true`) | `false` answers without ever looking for nearby places |
| `latitude` | `number \| null` | No | `-90…90`; where the user is, for nearby answers |
| `longitude` | `number \| null` | No | `-180…180` |
| `category` | `SearchType \| null` | No | Force a topical category instead of classifying |
| `max_results` | `integer \| null` | No | `1…20` sources to retrieve |
| `model` | `string \| null` | No | ≤ 100 chars |

**Example request**

```bash
curl -X POST http://127.0.0.1:8000/api/v1/search \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"message":"What is the current Bitcoin price?"}'
```

**Example success response** (abridged)

```json
{
  "success": true,
  "message": "Answered using web search.",
  "data": {
    "conversation_id": "6f1c9a2e-1f4b-4a2c-9c3d-8b7a5e2f1d90",
    "title": "Current Bitcoin price",
    "answer": "Bitcoin is trading at about … \n\nSources:\n1. https://…",
    "message": { "id": "…", "role": "assistant", "content": "…", "token_count": 210, "conversation_id": "…", "created_at": "…", "updated_at": "…" },
    "user_message": { "id": "…", "role": "user", "content": "What is the current Bitcoin price?", "token_count": 8, "conversation_id": "…", "created_at": "…", "updated_at": "…" },
    "decision": { "needs_search": true, "category": "finance", "query": "current Bitcoin price", "reason": "Asks for a live market figure.", "confidence": 0.95, "decided_by": "rule" },
    "results": [
      { "title": "Bitcoin price today", "url": "https://…", "domain": "coindesk.com", "snippet": "…", "published_at": "2026-08-03T20:00:00Z", "relevance": 0.94, "freshness": 0.99, "authority": 0.87, "rank_score": 0.93, "provider": "tavily" }
    ],
    "provider": "tavily",
    "cached": false,
    "search_duration_ms": 812.4,
    "model": "llama-3.3-70b-versatile",
    "usage": { "prompt_tokens": 980, "completion_tokens": 210, "total_tokens": 1190, "estimated": false },
    "latency_ms": 2611.7,
    "created": true,
    "place_intent": null,
    "places": [],
    "center": null,
    "location_required": false
  },
  "meta": { "request_id": "…" }
}
```

**The response `message` field** is `"Answered using web search."` when the web was consulted and
`"Answered directly."` when it was not — a cheap way to render a "searched the web" badge without
inspecting `decision`.

**Understanding the payload**

| Field | Use it for |
| --- | --- |
| `answer` | The text to render. Already ends with a `Sources:` list when the web was used. |
| `decision.needs_search` | Whether a search ran |
| `decision.decided_by` | `rule` (cheap heuristic), `model` (classifier), `override` (`force_search`) |
| `decision.category` | Topical `SearchType`, e.g. `finance`, `news` |
| `results` | Ranked sources — render as citation chips |
| `cached` | Whether the sources came from cache (no upstream call) |
| `place_intent` | Non-null when the message asked for somewhere to go |
| `places` | Nearby `BusinessResult[]` the answer drew on |
| `center` | The point the nearby search was centred on |
| `location_required` | **`true` means the question needs a location and none is known** — ask the browser for coordinates and retry with `latitude`/`longitude` |

**Notes** — Raw provider output is never returned as the answer; the model always rewrites it.
Results are de-duplicated and ranked by relevance, freshness and domain authority. An identical
in-flight question from the same user is rejected with `409 duplicate_request` — but identical
questions from *different* users are served from a shared cache, not rejected.

---

#### Ask a question and stream the answer

| | |
| --- | --- |
| **Method / Route** | `POST /api/v1/search/stream` |
| **Description** | Same pipeline as `POST /search`, streamed. |
| **Auth / Role** | Active / — |
| **Request body** | `SearchRequest` (identical to `POST /search`) |
| **Status codes** | `200` (`text/event-stream`), `401`, `404`, `422`, `429`, `502`, `503`, `504` |
| **Response** | SSE stream |

**Events, in the order they can appear**

| `event` | Fields | Meaning |
| --- | --- | --- |
| `location_required` | `category`, `message` | **Terminal.** The question needs a nearby place and no location is known. Show `message`, ask for coordinates, retry. |
| `places` | `category`, `center`, `results`, `provider`, `cached`, `duration_ms` | Nearby places the answer will use |
| `decision` | `decision` (`SearchDecision`) | Whether the web will be consulted, and why |
| `sources` | `results`, `provider`, `cached`, `duration_ms` | The ranked sources, before any token |
| `start` | `conversation_id`, `title`, `model`, `created`, `user_message_id` | Generation begins |
| `delta` | `content` | Text fragment |
| `done` | `conversation_id`, `message_id`, `model`, `usage`, `finish_reason`, `latency_ms` | Terminal, success |
| `error` | `code`, `message` | Terminal, failure |

**Notes** — This ordering is what makes a good UX: render "Searching the web…" on `decision`,
citation chips on `sources`, place cards on `places`, then stream the answer. `sources` is only
emitted when `decision.needs_search` is `true`. The stream ends with `data: [DONE]`.

---

#### List my searches

| | |
| --- | --- |
| **Method / Route** | `GET /api/v1/search/history` |
| **Description** | Searches the user has run, newest first. |
| **Auth / Role** | Active / — |
| **Status codes** | `200`, `401`, `422` |
| **Response** | `SearchHistoryResponse[]` + `meta.pagination` |

**Query parameters**

| Parameter | Type | Default | Description |
| --- | --- | --- | --- |
| `q` | `string` (≤200) | — | Matches the query text |
| `provider` | `string` (≤50) | — | Keep only this upstream's entries |
| `cached` | `boolean` | — | Only cached / only uncached entries |
| `since` | ISO-8601 datetime | — | Entries at or after this instant (UTC) |
| `until` | ISO-8601 datetime | — | Entries at or before this instant (UTC) |
| `page` | `integer` | `1` | 1-based page |
| `page_size` | `integer` | `20` | 1–100 |
| `sort_by` | `string` | `created_at` | `created_at`, `query`, `search_type`, `duration_ms`, `result_count` |
| `sort_order` | `asc \| desc` | `asc` | Direction |

**Example request**

```
GET /api/v1/search/history?q=bitcoin&cached=false&since=2026-07-01T00:00:00Z&page=1&page_size=20&sort_by=created_at&sort_order=desc
```

**Notes** — **Only searches that actually reached a provider are recorded.** Messages answered
without the web are not, and *map* searches appear under `/location/history` instead — the two
histories are disjoint, so clearing one never empties the other.

---

#### Delete one search

| | |
| --- | --- |
| **Method / Route** | `DELETE /api/v1/search/history/{entry_id}` |
| **Description** | Removes a single entry from the user's search history. |
| **Auth / Role** | Active / — |
| **Path parameters** | `entry_id` — `UUID`, required |
| **Status codes** | `200`, `401`, `404`, `422` |
| **Response** | `null` (message `"History entry deleted."`) |

**Notes** — An entry owned by someone else, or a *map* search, answers `404`.

---

#### Clear my search history

| | |
| --- | --- |
| **Method / Route** | `DELETE /api/v1/search/history` |
| **Description** | Deletes every recorded web search for the user. |
| **Auth / Role** | Active / — |
| **Status codes** | `200`, `401` |
| **Response** | `SearchDeletionResult` — `{ "deleted": 42 }`, message `"Deleted 42 history entr(ies)."` |

**Notes** — The conversations those searches informed are untouched.

---

#### My search statistics

| | |
| --- | --- |
| **Method / Route** | `GET /api/v1/search/history/statistics` |
| **Description** | How many searches were run, how many were cached, and the top queries. |
| **Auth / Role** | Active / — |
| **Status codes** | `200`, `401` |
| **Response** | `SearchHistoryStats` |

```json
{
  "success": true,
  "message": "Search statistics retrieved.",
  "data": { "total": 0, "cached": 0, "by_type": {}, "top_queries": [] },
  "meta": { "request_id": "…" }
}
```

---

### 17.7 Maps & Places

All `/location` routes are **Active** and carry the tighter per-account allowance. The upstreams are
OpenStreetMap services: **Nominatim** for geocoding and place search, **Overpass** for nearby
businesses. Answers are cached twice (Redis short-term, a database table long-term) because
Nominatim enforces a one-request-per-second policy that this client respects.

#### Resolve an address into coordinates (geocoding)

| | |
| --- | --- |
| **Method / Route** | `POST /api/v1/location/geocode` |
| **Description** | Forward geocoding through Nominatim. |
| **Auth / Role** | Active / — |
| **Request body** | `GeocodeRequest` |
| **Status codes** | `200`, `401`, `404`, `422`, `429`, `502`, `503`, `504` |
| **Response** | `LocationResponse[]` (message `"Address resolved."`) |

| Field | Type | Required | Validation |
| --- | --- | --- | --- |
| `address` | `string` | Yes | 2–500 chars |
| `country_code` | `string \| null` | No | ISO 3166-1 alpha-2, pattern `^[A-Za-z]{2}$` |
| `limit` | `integer` | No (`1`) | `1…10` |

**Example request**

```bash
curl -X POST http://127.0.0.1:8000/api/v1/location/geocode \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"address":"Empress Market, Karachi","limit":1}'
```

**Example success response**

```json
{
  "success": true,
  "message": "Address resolved.",
  "data": [
    {
      "display_name": "Empress Market, Saddar, Karachi, Sindh, Pakistan",
      "latitude": 24.8607,
      "longitude": 67.0299,
      "address": "Empress Market",
      "city": "Karachi",
      "state": "Sindh",
      "country": "Pakistan",
      "country_code": "pk",
      "postal_code": "74400",
      "place_type": "marketplace",
      "osm_url": "https://www.openstreetmap.org/way/123456",
      "provider": "nominatim",
      "cached": false
    }
  ],
  "meta": { "request_id": "…" }
}
```

**Notes** — Best match first; raise `limit` to offer alternatives in a picker. `404 location_not_found`
means the address could not be resolved. `cached: true` means no upstream call was made.

---

#### Resolve coordinates into an address (reverse geocoding)

| | |
| --- | --- |
| **Method / Route** | `POST /api/v1/location/reverse-geocode` |
| **Description** | Turns a latitude/longitude into a street address, city and country. |
| **Auth / Role** | Active / — |
| **Request body** | `ReverseGeocodeRequest` — `latitude` (`-90…90`, required), `longitude` (`-180…180`, required) |
| **Status codes** | `200`, `401`, `404`, `422`, `429`, `502`, `503`, `504` |
| **Response** | `LocationResponse` (single object, message `"Coordinates resolved."`) |

```bash
curl -X POST http://127.0.0.1:8000/api/v1/location/reverse-geocode \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"latitude":24.8607,"longitude":67.0011}'
```

**Notes** — Coordinates are rounded before becoming a cache key, so callers a few metres apart share
one answer. Use this to turn `navigator.geolocation` output into a human-readable label.

---

#### Search for a place by name

| | |
| --- | --- |
| **Method / Route** | `POST /api/v1/location/search` |
| **Description** | Free-text place search — `Karachi airport`, `Empress Market`, `Heathrow`. |
| **Auth / Role** | Active / — |
| **Request body** | `PlaceSearchRequest` |
| **Status codes** | `200`, `401`, `422`, `429`, `502`, `503`, `504` |
| **Response** | `LocationResponse[]` (message `"Found N place(s)."`) |

| Field | Type | Required | Validation |
| --- | --- | --- | --- |
| `query` | `string` | Yes | 2–500 chars |
| `latitude` | `number \| null` | No | `-90…90`; biases results near this point |
| `longitude` | `number \| null` | No | `-180…180` |
| `country_code` | `string \| null` | No | `^[A-Za-z]{2}$` |
| `limit` | `integer` | No (`5`) | `1…20` |

**Notes** — This searches the **map**, not the businesses around you. For "plumbers near me" use
`POST /location/nearby`. Passing coordinates disambiguates names that repeat across countries.

---

#### Find businesses near a point (nearby / business search)

| | |
| --- | --- |
| **Method / Route** | `POST /api/v1/location/nearby` |
| **Description** | Searches OpenStreetMap through Overpass for places of a category around a point. |
| **Auth / Role** | Active / — |
| **Request body** | `NearbySearchRequest` |
| **Status codes** | `200`, `400`, `401`, `404`, `422`, `429`, `502`, `503`, `504` |
| **Response** | `NearbyResponse` |

| Field | Type | Required | Validation |
| --- | --- | --- | --- |
| `category` | `PlaceCategory \| null` | No | One of the 34 categories in [§24](#24-enumerations) |
| `keyword` | `string \| null` | No | ≤ 200 chars; matched against names **and** used to infer a category |
| `latitude` | `number \| null` | No | `-90…90` |
| `longitude` | `number \| null` | No | `-180…180` |
| `address` | `string \| null` | No | ≤ 500 chars; geocoded first |
| `radius_meters` | `integer` | No (`3000`) | `50…50000` |
| `limit` | `integer` | No (`20`) | `1…100` |
| `open_now` | `boolean` | No (`false`) | Keep only places whose opening hours say they are open |
| `sort_by` | `PlaceSortOrder` | No (`relevance`) | `relevance`, `distance`, `rating`, `name` |
| `save_location` | `boolean` | No (`true`) | Remember these coordinates as the user's location |

**Where the search is centred**, in priority order:

1. `latitude` + `longitude` if supplied;
2. otherwise `address`, geocoded first;
3. otherwise the location last recorded for the signed-in user.

With none of the three available the request fails with `400 location_required` rather than guessing.

**Example request**

```bash
curl -X POST http://127.0.0.1:8000/api/v1/location/nearby \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"category":"plumber","latitude":24.8607,"longitude":67.0011,"radius_meters":3000}'
```

**Example success response** (abridged)

```json
{
  "success": true,
  "message": "Found 12 plumber(s) nearby.",
  "data": {
    "category": "plumber",
    "center": { "latitude": 24.8607, "longitude": 67.0011 },
    "radius_meters": 3000,
    "location": { "display_name": "Saddar, Karachi…", "latitude": 24.8607, "longitude": 67.0011, "provider": "nominatim", "cached": true },
    "results": [
      {
        "name": "Ali Plumbing",
        "category": "plumber",
        "osm_type": "node",
        "osm_id": 5121933044,
        "latitude": 24.862,
        "longitude": 67.002,
        "address": "Preedy Street",
        "city": "Karachi",
        "distance_meters": 184.2,
        "osm_url": "https://www.openstreetmap.org/node/5121933044",
        "phone": "+92 300 1234567",
        "website": null,
        "opening_hours": { "raw": "Mo-Sa 09:00-21:00", "open_now": true },
        "rating": null,
        "completeness": 0.75,
        "popularity": 0.4,
        "rank_score": 0.81,
        "tags": { "shop": "hardware" }
      }
    ],
    "total": 12,
    "provider": "overpass",
    "cached": false,
    "duration_ms": 1420.8
  },
  "meta": { "request_id": "…" }
}
```

**Example error response** (`400`)

```json
{ "success": false, "message": "Share your location, or include an address, to search nearby.", "data": null,
  "meta": { "request_id": "…", "error": { "code": "location_required", "message": "Share your location, or include an address, to search nearby." } } }
```

**Notes** — The default `relevance` ordering blends proximity, how completely each entry is
described (`completeness`) and how established the place appears (`popularity`) into `rank_score`.
`rating` is usually `null` — OpenStreetMap rarely carries ratings; do not build a star-rating UI that
assumes it. `open_now` filtering depends on the `opening_hours` tag being present. With
`save_location: true` (the default) the coordinates become the user's stored location, which later
requests and the assistant can reuse.

---

#### Get my stored location

| | |
| --- | --- |
| **Method / Route** | `GET /api/v1/location/me` |
| **Description** | Coordinates the backend holds for the user, plus city/country from their profile. |
| **Auth / Role** | Active / — |
| **Status codes** | `200`, `401` |
| **Response** | `UserLocation` |

```json
{
  "success": true,
  "message": "Location retrieved.",
  "data": { "latitude": null, "longitude": null, "updated_at": null, "city": null, "country": null },
  "meta": { "request_id": "…" }
}
```

**Notes** — This is what the assistant consults before asking where you are. All fields are `null`
until a nearby search with `save_location: true` runs.

---

#### Forget my stored location

| | |
| --- | --- |
| **Method / Route** | `DELETE /api/v1/location/me` |
| **Description** | Clears the coordinates held for the user. |
| **Auth / Role** | Active / — |
| **Status codes** | `200`, `401` |
| **Response** | `UserLocation` (all coordinate fields `null`, message `"Location cleared."`) |

**Notes** — The profile's city and country are untouched. Wire this to a privacy setting.

---

#### List my location searches

| | |
| --- | --- |
| **Method / Route** | `GET /api/v1/location/history` |
| **Description** | Nearby searches the user has run — what, where, within what radius, how long it took and how many places came back. |
| **Auth / Role** | Active / — |
| **Status codes** | `200`, `401`, `422` |
| **Response** | `LocationHistoryResponse[]` + `meta.pagination` |

**Query parameters** — identical to `GET /search/history`: `q`, `provider`, `cached`, `since`,
`until`, `page`, `page_size`, `sort_by`, `sort_order`.

**Notes** — Separate from the web-search history at `/search/history`.

---

#### Delete one location search

| | |
| --- | --- |
| **Method / Route** | `DELETE /api/v1/location/history/{entry_id}` |
| **Description** | Removes a single entry from the user's location history. |
| **Auth / Role** | Active / — |
| **Path parameters** | `entry_id` — `UUID`, required |
| **Status codes** | `200`, `401`, `404`, `422` |
| **Response** | `null` (message `"History entry deleted."`) |

**Notes** — An entry owned by someone else — or a *web* search — answers `404`.

---

#### Clear my location history

| | |
| --- | --- |
| **Method / Route** | `DELETE /api/v1/location/history` |
| **Description** | Deletes every recorded nearby search for the user. |
| **Auth / Role** | Active / — |
| **Status codes** | `200`, `401` |
| **Response** | `LocationDeletionResult` — `{ "deleted": 7 }`, message `"Deleted 7 history entr(ies)."` |

---

#### My location statistics

| | |
| --- | --- |
| **Method / Route** | `GET /api/v1/location/history/statistics` |
| **Description** | How many nearby searches were run, how many were cached, and the most frequent ones. |
| **Auth / Role** | Active / — |
| **Status codes** | `200`, `401` |
| **Response** | `LocationHistoryStats` — `{ total, cached, by_category, top_queries }` |

---

### 17.8 Favourites

A favourite is a **pointer, not a copy**. It records which entity was saved — `type` plus the
provider's `external_id` — along with whatever payload you pass as `metadata`, so a list can be
rendered later without calling that provider again.

Categories: `business`, `place`, `property`, `hotel`, `restaurant`, `conversation`, `search`, `other`.

#### Save a favourite

| | |
| --- | --- |
| **Method / Route** | `POST /api/v1/favorites` |
| **Description** | Bookmarks an entity for the signed-in user. |
| **Auth / Role** | Active / — |
| **Request body** | `AddFavoriteRequest` |
| **Status codes** | `201`, `401`, `422` |
| **Response** | `FavoriteResponse` (message `"Favourite saved."`) |

| Field | Type | Required | Validation |
| --- | --- | --- | --- |
| `title` | `string` | Yes | 1–255 chars, must not be blank |
| `type` | `FavoriteType` | No (`"other"`) | One of the eight categories |
| `external_id` | `string` | Yes | 1–255 chars — the provider's identifier |
| `metadata` | `object` | No (`{}`) | Free-form JSON kept alongside the bookmark |

> **Field-name warning.** The field is `type`, **not** `favorite_type`, and `metadata`, **not**
> `item_metadata`. Unknown fields are silently ignored, so sending `favorite_type` stores the
> default `"other"` with no error.

**Example request**

```bash
curl -X POST http://127.0.0.1:8000/api/v1/favorites \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{
        "title": "Ali Plumbing",
        "type": "business",
        "external_id": "node/5121933044",
        "metadata": { "latitude": 24.862, "longitude": 67.002, "phone": "+92 300 1234567" }
      }'
```

**Example success response** (`201`, live capture)

```json
{
  "success": true,
  "message": "Favourite saved.",
  "data": {
    "id": "61557342-8e05-4e3b-8baf-b2119f538ae3",
    "created_at": "2026-08-03T22:35:19.206952Z",
    "updated_at": "2026-08-03T22:35:19.206967Z",
    "user_id": "fecc2c80-888d-4cc7-81a7-0757f6b1d7b3",
    "title": "Ali Plumbing",
    "type": "business",
    "external_id": "node/5121933044",
    "metadata": { "phone": "+92 300 1234567", "latitude": 24.862, "longitude": 67.002 }
  },
  "meta": { "request_id": "…" }
}
```

**Example error response** (`422`, live capture)

```json
{
  "success": false,
  "message": "Request validation failed.",
  "data": null,
  "meta": {
    "request_id": "426103d7-0d65-4f46-8fbf-33e737bf1d51",
    "error": {
      "code": "validation_error",
      "message": "Request validation failed.",
      "details": [
        { "field": "body.title", "message": "Value error, value must not be blank", "type": "value_error" },
        { "field": "body.external_id", "message": "Field required", "type": "missing" }
      ]
    }
  }
}
```

**Notes** — **Saving the same entity twice is not an error**: the second call refreshes the title and
metadata and returns the same row. This makes the star button idempotent. `title` and `metadata` are
sanitised on the way in (markup stripped, Unicode normalised).

---

#### List my favourites

| | |
| --- | --- |
| **Method / Route** | `GET /api/v1/favorites` |
| **Description** | The user's bookmarks, newest first. |
| **Auth / Role** | Active / — |
| **Status codes** | `200`, `401`, `422` |
| **Response** | `FavoriteResponse[]` + `meta.pagination` |

**Query parameters**

| Parameter | Type | Default | Description |
| --- | --- | --- | --- |
| `type` | `FavoriteType` | — | Restrict to one category |
| `q` | `string` (≤200) | — | Matches `title` and `external_id` |
| `page` | `integer` | `1` | 1-based page |
| `page_size` | `integer` | `20` | 1–100 |
| `sort_by` | `string` | `created_at` | `created_at`, `updated_at`, `title`, `type` |
| `sort_order` | `asc \| desc` | `asc` | Direction |

**Example request** — this is the "search favourites" capability:

```
GET /api/v1/favorites?q=plumbing&type=business&page=1&page_size=20
```

**Notes** — `q` and `type` compose. Passing `q` searches title **and** provider id, so a user can
find a bookmark by either.

---

#### Get one favourite

| | |
| --- | --- |
| **Method / Route** | `GET /api/v1/favorites/{favorite_id}` |
| **Description** | A single bookmark owned by the signed-in user. |
| **Auth / Role** | Active / — |
| **Path parameters** | `favorite_id` — `UUID`, required |
| **Status codes** | `200`, `401`, `404`, `422` |
| **Response** | `FavoriteResponse` (message `"Favourite retrieved."`) |

**Example error response** (`404`, live capture)

```json
{ "success": false, "message": "The requested favourite was not found.", "data": null,
  "meta": { "request_id": "baba6f38-9e44-404a-a0df-4a87e332f283", "error": { "code": "not_found", "message": "The requested favourite was not found." } } }
```

**Notes** — A bookmark belonging to someone else answers `404`, not `403`, so identifiers cannot be
probed.

---

#### Edit a favourite

| | |
| --- | --- |
| **Method / Route** | `PATCH /api/v1/favorites/{favorite_id}` |
| **Description** | Updates a bookmark's display title or stored payload. |
| **Auth / Role** | Active / — |
| **Path parameters** | `favorite_id` — `UUID`, required |
| **Request body** | `UpdateFavoriteRequest` |
| **Status codes** | `200`, `401`, `404`, `422` |
| **Response** | `FavoriteResponse` (message `"Favourite updated."`) |

| Field | Type | Validation |
| --- | --- | --- |
| `title` | `string \| null` | 1–255 chars |
| `metadata` | `object \| null` | Free-form JSON; replaces the stored payload |

**Notes** — Omitted fields are left untouched. `type` and `external_id` are immutable — to
re-categorise, delete and re-save.

---

#### Remove a favourite

| | |
| --- | --- |
| **Method / Route** | `DELETE /api/v1/favorites/{favorite_id}` |
| **Description** | Deletes one bookmark. |
| **Auth / Role** | Active / — |
| **Path parameters** | `favorite_id` — `UUID`, required |
| **Status codes** | `200`, `401`, `404`, `422` |
| **Response** | `null` (message `"Favourite removed."`) |

---

#### Remove favourites in bulk

| | |
| --- | --- |
| **Method / Route** | `DELETE /api/v1/favorites` |
| **Description** | Un-stars one entity by provider identifier, or clears every bookmark. |
| **Auth / Role** | Active / — |
| **Status codes** | `200`, `401`, `404`, `422` |
| **Response** | `FavoriteDeletionResult` — `{ "deleted": N }`, message `"Removed N favourite(s)."` |

**Query parameters**

| Parameter | Type | Description |
| --- | --- | --- |
| `type` | `FavoriteType` | Category of the entity to un-star |
| `external_id` | `string` (≤255) | Provider identifier to un-star |

**Example request** — un-star a place the user is looking at, without knowing the bookmark's own id:

```
DELETE /api/v1/favorites?type=business&external_id=node%2F5121933044
```

Pass **neither** parameter to clear every bookmark the user holds:

```
DELETE /api/v1/favorites
```

**Notes** — This is the endpoint a filled-star toggle should call. `404` means that entity was not
bookmarked.

---

#### My favourite categories

| | |
| --- | --- |
| **Method / Route** | `GET /api/v1/favorites/categories` |
| **Description** | How many bookmarks the user holds in each category, largest first. |
| **Auth / Role** | Active / — |
| **Status codes** | `200`, `401` |
| **Response** | `FavoriteStats` |

**Example success response** (live capture)

```json
{
  "success": true,
  "message": "Favourite counts retrieved.",
  "data": {
    "total": 1,
    "categories": [ { "type": "business", "label": "business", "count": 1 } ]
  },
  "meta": { "request_id": "…" }
}
```

**Notes** — Categories with no bookmarks are omitted, so an empty account returns an empty list
rather than a row of zeroes. Use it to build filter chips with counts.

---

### 17.9 Dashboard

#### My dashboard

| | |
| --- | --- |
| **Method / Route** | `GET /api/v1/dashboard` |
| **Description** | Everything the home screen needs, in one request. |
| **Auth / Role** | Active / — |
| **Parameters** | None |
| **Status codes** | `200`, `401` |
| **Response** | `DashboardSummary` |

**Example success response** (live capture, new account)

```json
{
  "success": true,
  "message": "Dashboard retrieved.",
  "data": {
    "chats": { "total": 0, "archived": 0, "pinned": 0, "messages": 0, "messages_sent": 0 },
    "searches": { "total": 0, "web": 0, "map": 0, "cached": 0, "cache_hit_rate": 0.0, "by_type": {} },
    "favorites": { "total": 0, "by_type": {} },
    "ai_usage": { "total_tokens": 0, "conversations": 0, "average_tokens_per_conversation": 0.0 },
    "recent_activity": [],
    "since": "2026-07-27T22:34:36.578966Z",
    "generated_at": "2026-08-03T22:34:41.041264Z"
  },
  "meta": { "request_id": "e7d4f0c5-dc13-4567-a194-e4206ea13710" }
}
```

**Payload map**

| Section | Fields | Meaning |
| --- | --- | --- |
| `chats` | `total`, `archived`, `pinned`, `messages`, `messages_sent` | Conversation activity |
| `searches` | `total`, `web`, `map`, `cached`, `cache_hit_rate`, `by_type` | Search activity; `by_type` is keyed by `SearchType` |
| `favorites` | `total`, `by_type` | Bookmarks, keyed by `FavoriteType` |
| `ai_usage` | `total_tokens`, `conversations`, `average_tokens_per_conversation` | Model spend |
| `recent_activity` | `ActivityEntry[]` | Latest conversations and searches merged into one feed, newest first |
| `since` | ISO datetime | Start of the "recent" window (7 days) |
| `generated_at` | ISO datetime | When the summary was built |

`ActivityEntry` — `{ kind: "conversation" | "search", title, reference, occurred_at, details }`.
`reference` is the underlying record's id: route to `/chat/<reference>` for a conversation.

**Notes** — This is the **only** dashboard endpoint; it deliberately replaces half a dozen
round-trips. Every figure is a count or a small ordered read — nothing scans the user's whole
history — and the payload is cached per user and invalidated when the user's data changes, so
polling it is cheap.

---

### 17.10 Administration

**Every endpoint in this section requires an active account with `is_superuser = true`.** A normal
account receives:

```json
{ "success": false, "message": "This action requires elevated privileges.", "data": null,
  "meta": { "request_id": "867181a3-9347-4719-b3eb-9a874c04a135", "error": { "code": "forbidden", "message": "This action requires elevated privileges." } } }
```

Gate the admin navigation on `is_superuser` from `GET /users/me` or `GET /users/me/account` rather
than probing these endpoints.

#### List accounts

| | |
| --- | --- |
| **Method / Route** | `GET /api/v1/admin/users` |
| **Description** | Every account, newest first, with pagination metadata. |
| **Auth / Role** | Superuser / **superuser** |
| **Status codes** | `200`, `401`, `403`, `422` |
| **Response** | `UserResponse[]` + `meta.pagination` (message `"Accounts retrieved."`) |

**Query parameters**

| Parameter | Type | Default | Description |
| --- | --- | --- | --- |
| `q` | `string` (≤200) | — | Matches email address, username and name |
| `is_active` | `boolean` | — | Filter on the active flag |
| `is_verified` | `boolean` | — | Filter on the verified flag |
| `is_superuser` | `boolean` | — | Filter on platform privileges |
| `include_deleted` | `boolean` | `false` | Include closed accounts |
| `page` | `integer` | `1` | 1-based page |
| `page_size` | `integer` | `20` | 1–100 |
| `sort_by` | `string` | `created_at` | `created_at`, `updated_at`, `email`, `username`, `last_login`, `deleted_at` |
| `sort_order` | `asc \| desc` | `asc` | Direction |

**Notes** — Closed accounts are hidden by default; an operator is rarely looking for them.

---

#### Inspect an account

| | |
| --- | --- |
| **Method / Route** | `GET /api/v1/admin/users/{user_id}` |
| **Description** | One account — including a closed one — with what it owns. |
| **Auth / Role** | Superuser / **superuser** |
| **Path parameters** | `user_id` — `UUID`, required |
| **Status codes** | `200`, `401`, `403`, `404`, `422` |
| **Response** | `AdminUserDetail` (message `"Account retrieved."`) |

```json
{
  "success": true,
  "message": "Account retrieved.",
  "data": {
    "id": "fecc2c80-888d-4cc7-81a7-0757f6b1d7b3",
    "email": "ali@example.com",
    "username": "ali",
    "display_name": "Ali Raza",
    "is_active": true,
    "is_verified": false,
    "is_superuser": false,
    "is_deleted": false,
    "last_login": "2026-08-03T22:34:30.016163Z",
    "created_at": "2026-08-01T09:11:02.550Z",
    "deleted_at": null,
    "conversations": 12,
    "messages": 148,
    "searches": 31,
    "favorites": 4,
    "total_tokens": 51230
  },
  "meta": { "request_id": "…" }
}
```

---

#### Account statistics

| | |
| --- | --- |
| **Method / Route** | `GET /api/v1/admin/users/statistics` |
| **Description** | How many accounts exist, split by active, verified, closed and privileged. |
| **Auth / Role** | Superuser / **superuser** |
| **Status codes** | `200`, `401`, `403` |
| **Response** | `UserStatistics` — `{ total, active, inactive, verified, deleted, superusers }` |

---

#### Disable an account

| | |
| --- | --- |
| **Method / Route** | `POST /api/v1/admin/users/{user_id}/disable` |
| **Description** | Suspends an account: it can no longer sign in or use a token. |
| **Auth / Role** | Superuser / **superuser** |
| **Path parameters** | `user_id` — `UUID`, required |
| **Request body** | None |
| **Status codes** | `200`, `401`, `403`, `404`, `422` |
| **Response** | `AdminActionResult` — `{ user, action }` (message `"Account disabled."`) |

**Notes** — Nothing the account owns is touched. **An administrator cannot disable their own
account** — that request is refused, because it is the quickest way to lock an operator out of the
platform they administer.

---

#### Enable an account

| | |
| --- | --- |
| **Method / Route** | `POST /api/v1/admin/users/{user_id}/enable` |
| **Description** | Re-enables a suspended account, and reopens a closed one. |
| **Auth / Role** | Superuser / **superuser** |
| **Path parameters** | `user_id` — `UUID`, required |
| **Status codes** | `200`, `401`, `403`, `404`, `422` |
| **Response** | `AdminActionResult` (message `"Account enabled."`) |

**Notes** — Everything the account owns is still there: closing never removed it.

---

#### Close an account

| | |
| --- | --- |
| **Method / Route** | `DELETE /api/v1/admin/users/{user_id}` |
| **Description** | Closes an account: `is_active` becomes `false` and `deleted_at` is stamped. |
| **Auth / Role** | Superuser / **superuser** |
| **Path parameters** | `user_id` — `UUID`, required |
| **Status codes** | `200`, `401`, `403`, `404`, `422` |
| **Response** | `AdminActionResult` (message `"Account closed."`) |

**Notes** — **Nothing is removed.** Conversations, searches and bookmarks are the user's data, and a
mistaken click must be undoable with `POST /admin/users/{user_id}/enable`. Refused for the acting
administrator's own account, and for the **last remaining administrator**.

---

#### Platform statistics

| | |
| --- | --- |
| **Method / Route** | `GET /api/v1/admin/statistics` |
| **Description** | The size of the platform, alongside the request and cache counters of the worker that answered. |
| **Auth / Role** | Superuser / **superuser** |
| **Status codes** | `200`, `401`, `403` |
| **Response** | `PlatformStatistics` |

```json
{
  "success": true,
  "message": "Platform statistics retrieved.",
  "data": {
    "users": { "total": 128, "active": 121, "inactive": 7, "verified": 64, "deleted": 3, "superusers": 2 },
    "conversations": 940,
    "messages": 11302,
    "searches": 2210,
    "favorites": 388,
    "requests": 51204,
    "cache": { "hits": 9021, "misses": 1440, "hit_rate": 0.862 },
    "uptime_seconds": 84213.4
  },
  "meta": { "request_id": "…" }
}
```

**Notes** — Stored totals are platform-wide; the `requests` and `cache` figures describe **one
process**, so behind several workers they differ between calls. Do not present them as a platform
total.

---

#### Database statistics

| | |
| --- | --- |
| **Method / Route** | `GET /api/v1/admin/statistics/database` |
| **Description** | Exact row counts per table plus connection-pool state and probe latency. |
| **Auth / Role** | Superuser / **superuser** |
| **Status codes** | `200`, `401`, `403` |
| **Response** | `DatabaseStatistics` — `{ healthy, latency_ms, host, pool, tables, rows }` |

**Notes** — Counts are exact rather than estimated; the tables are small enough for that to be cheap.

---

#### Cache statistics

| | |
| --- | --- |
| **Method / Route** | `GET /api/v1/admin/statistics/cache` |
| **Description** | Hit and miss counters for this worker plus what each namespace holds. |
| **Auth / Role** | Superuser / **superuser** |
| **Status codes** | `200`, `401`, `403` |
| **Response** | `Record<string, unknown>` |

**Notes** — Entry counts come from a scan and are a snapshot, not a live figure.

---

#### Redis statistics

| | |
| --- | --- |
| **Method / Route** | `GET /api/v1/admin/statistics/redis` |
| **Description** | Redis health, probe latency, pool usage and how many times this worker rebuilt its pool. |
| **Auth / Role** | Superuser / **superuser** |
| **Status codes** | `200`, `401`, `403` |
| **Response** | `Record<string, unknown>` |

**Notes** — A rising `reconnects` figure is the first sign of an unstable link — worth surfacing as
a warning badge in an ops dashboard.

---

### 17.11 Operations

`GET /api/v1/system/health` is **public**. Every other endpoint in this section requires a
**superuser**.

#### Deep health report

| | |
| --- | --- |
| **Method / Route** | `GET /api/v1/system/health` |
| **Description** | Dependency status alongside the pressure the process is under. |
| **Auth / Role** | None / — |
| **Status codes** | `200` |
| **Response** | `SystemHealthReport` |

**Notes** — Open deliberately, so an orchestrator can read it without holding credentials; it
exposes no user data and no configuration secrets. **Always answers `200`** so the report stays
readable while things are broken — use `/health/ready` for a readiness gate. `status` is `degraded`
when one dependency fails and `unhealthy` when all do. Exempt from rate limiting.

---

#### Runtime metrics for this worker

| | |
| --- | --- |
| **Method / Route** | `GET /api/v1/system/metrics` |
| **Description** | Everything measured since this process started. |
| **Auth / Role** | Superuser / **superuser** |
| **Status codes** | `200`, `401`, `403` |
| **Response** | `MetricsResponse` (message `"Metrics retrieved."`) |

Contents: request counts and durations (mean, p50, p95, p99, maximum), the slowest recent requests
with their request ids, cache hit/miss rates per namespace, latency and failure counts for Groq,
Tavily, Nominatim and Overpass, rate-limit rejections, streaming counts and background-task runs.

**Notes** — Percentiles are read off fixed buckets, so a reported p95 is the upper edge of its
bucket rather than an exact sample. Behind several workers each reply covers only the worker that
answered.

---

#### Reset the metrics counters

| | |
| --- | --- |
| **Method / Route** | `DELETE /api/v1/system/metrics` |
| **Description** | Clears every counter and returns the snapshot taken immediately before. |
| **Auth / Role** | Superuser / **superuser** |
| **Status codes** | `200`, `401`, `403` |
| **Response** | `MetricsResponse` (message `"Metrics reset."`) |

**Notes** — Useful right after a deployment, so the previous release's numbers are not averaged into
the new one.

---

#### Cache state and effectiveness

| | |
| --- | --- |
| **Method / Route** | `GET /api/v1/system/cache` |
| **Description** | What the cache holds per namespace, with hit/miss counters and Redis pool usage. |
| **Auth / Role** | Superuser / **superuser** |
| **Status codes** | `200`, `401`, `403` |
| **Response** | `CacheReport` (message `"Cache report retrieved."`) |

**Notes** — A namespace reporting `error` could not be read; the cache keeps working because every
operation on it fails open.

---

#### Purge cached payloads

| | |
| --- | --- |
| **Method / Route** | `DELETE /api/v1/system/cache` |
| **Description** | Deletes cached payloads from one namespace or all of them. |
| **Auth / Role** | Superuser / **superuser** |
| **Request body** | `CachePurgeRequest` — `{ "namespace": "…" \| null }` (≤64 chars; omit to clear everything) |
| **Status codes** | `200`, `401`, `403`, `422` |
| **Response** | `CachePurgeResult` — `{ removed, namespace }` |

**Notes** — A blunt instrument kept for incidents. Ordinary invalidation happens on its own when
the underlying data changes.

---

#### Run the housekeeping jobs

| | |
| --- | --- |
| **Method / Route** | `POST /api/v1/system/maintenance` |
| **Description** | Runs the background cleanups: abandoned conversations, expired provider-cache rows, aged search history, rotated log files and orphaned uploads. |
| **Auth / Role** | Superuser / **superuser** |
| **Request body** | `MaintenanceRequest` |
| **Status codes** | `202`, `401`, `403`, `422` |
| **Response** | `MaintenanceResponse` (message `"Maintenance scheduled."`) |

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `tasks` | `MaintenanceTask[] \| null` | `null` (all) | `conversations`, `expired_cache`, `search_history`, `logs`, `temporary_files` |
| `wait` | `boolean` | `false` | Run inline and return per-job results instead of scheduling |

```json
{ "tasks": ["expired_cache", "logs"], "wait": true }
```

**Notes** — By default the jobs are scheduled and the response returns immediately with
`scheduled: true`, which makes this safe to trigger from a cron ping. Each job takes a short Redis
lock, so triggering it on every worker at once still does the work once. Deletes are batched, and a
job that fails is reported in `failed` without stopping the others.

---

## 18. Streaming Integration Guide

### 18.1 Why not `EventSource`

The browser's `EventSource` API only issues `GET` requests and cannot set custom headers, so it can
neither send the JSON body nor the `Authorization` header these endpoints need. Use `fetch()` with
a `ReadableStream` reader.

### 18.2 A reusable SSE reader

```ts
// lib/api/stream.ts
export type SSEHandler = (event: Record<string, unknown>) => void;

export async function readSSE(
  response: Response,
  onEvent: SSEHandler,
): Promise<void> {
  if (!response.body) throw new Error("This browser does not support streaming responses.");

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";

  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;

      buffer += decoder.decode(value, { stream: true });

      // Frames are separated by a blank line.
      const frames = buffer.split("\n\n");
      buffer = frames.pop() ?? "";

      for (const frame of frames) {
        for (const line of frame.split("\n")) {
          if (!line.startsWith("data:")) continue;   // ignore ":" keep-alive comments
          const payload = line.slice(5).trim();
          if (payload === "[DONE]") return;          // terminal sentinel
          try {
            onEvent(JSON.parse(payload));
          } catch {
            // A partial frame can never reach here because we split on "\n\n",
            // so a parse failure means malformed output worth surfacing.
            console.warn("Unparseable SSE frame", payload);
          }
        }
      }
    }
  } finally {
    reader.releaseLock();
  }
}
```

### 18.3 Streaming a chat reply

```ts
// lib/api/chat.ts
import { readSSE } from "./stream";

export interface StreamChatOptions {
  message: string;
  conversationId?: string;
  accessToken: string;
  signal?: AbortSignal;
  onStart?: (e: { conversation_id: string; title: string; model: string; created: boolean; user_message_id: string }) => void;
  onDelta?: (text: string) => void;
  onDone?: (e: { conversation_id: string; message_id: string; usage: TokenUsage; latency_ms: number }) => void;
  onError?: (e: { code: string; message: string }) => void;
}

const BASE = process.env.NEXT_PUBLIC_API_BASE_URL!;

export async function streamChat(opts: StreamChatOptions): Promise<void> {
  const response = await fetch(`${BASE}/api/v1/chat/stream`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      Accept: "text/event-stream",
      Authorization: `Bearer ${opts.accessToken}`,
    },
    body: JSON.stringify({
      message: opts.message,
      conversation_id: opts.conversationId ?? null,
    }),
    signal: opts.signal,
  });

  // Failures *before* the stream opens are ordinary HTTP errors with the JSON envelope.
  if (!response.ok) {
    const envelope = await response.json().catch(() => null);
    const code = envelope?.meta?.error?.code ?? "internal_error";
    const message = envelope?.message ?? response.statusText;
    opts.onError?.({ code, message });
    throw Object.assign(new Error(message), { status: response.status, code });
  }

  await readSSE(response, (event) => {
    switch (event.event) {
      case "start":  opts.onStart?.(event as never); break;
      case "delta":  opts.onDelta?.(event.content as string); break;   // append verbatim
      case "done":   opts.onDone?.(event as never); break;
      case "error":  opts.onError?.(event as never); break;
    }
  });
}
```

### 18.4 Cancelling with `AbortController`

```ts
const controller = new AbortController();

// Kick off the stream.
streamChat({
  message: "Explain database indexes.",
  accessToken,
  signal: controller.signal,
  onDelta: (text) => setReply((prev) => prev + text),
}).catch((err) => {
  if (err.name === "AbortError") return;   // user pressed Stop — not an error
  showToast(err.message);
});

// Later, from a "Stop generating" button:
controller.abort();
```

Aborting closes the connection; the server notices the cancellation and stops generating. The
partial reply is **not** persisted, so nothing needs cleaning up client-side beyond your own state.
Always abort in a React `useEffect` cleanup so a navigation does not leave a stream running.

### 18.5 Streaming a search answer

The search stream emits everything the chat stream does, **plus** four earlier events. A complete
handler:

```ts
await readSSE(response, (event) => {
  switch (event.event) {
    case "location_required":
      // Terminal. Ask for coordinates and retry the request with latitude/longitude.
      askForLocation(event.message as string, event.category as string | null);
      break;
    case "places":
      setPlaces(event.results as BusinessResult[]);
      setCenter(event.center as Coordinates | null);
      break;
    case "decision":
      setSearching((event.decision as SearchDecision).needs_search);
      break;
    case "sources":
      setSources(event.results as SearchResult[]);   // render citation chips
      break;
    case "start":
      setConversationId(event.conversation_id as string);
      break;
    case "delta":
      setAnswer((prev) => prev + (event.content as string));
      break;
    case "done":
      setUsage(event.usage as TokenUsage);
      setStreaming(false);
      break;
    case "error":
      setError(event as { code: string; message: string });
      setStreaming(false);
      break;
  }
});
```

### 18.6 Streaming rules to respect

| Rule | Why |
| --- | --- |
| Append `delta.content` **verbatim** | A fragment is often just the space between two words. Trimming destroys the spacing. |
| Treat `done` and `error` as terminal | Exactly one of them arrives per stream. |
| Stop at `data: [DONE]` | The sentinel marks the end; nothing follows it. |
| Ignore lines starting with `:` | Keep-alive comments. |
| Handle pre-stream HTTP errors separately | `401`, `429`, `503` arrive as status codes, not events. |
| Do not retry a stream automatically | The user's message is already persisted; a blind retry duplicates it. Offer a "Regenerate" button instead. |
| Disable the send button while streaming | Prevents the `409 duplicate_request` path entirely. |

### 18.7 Next.js specifics

- Stream from a **Client Component** (`"use client"`). Server Components cannot hold the incremental
  UI state.
- If you proxy through a Next.js Route Handler, set `export const runtime = "edge"` or
  `export const dynamic = "force-dynamic"` and pipe `response.body` through unchanged — do not
  `await response.text()`, which buffers the whole stream and defeats the point.
- Disable response buffering in any reverse proxy in front of the backend
  (`proxy_buffering off;` in nginx), or tokens arrive in one burst at the end.

---

## 19. File Upload Integration Guide

### 19.1 Contract

| Property | Value |
| --- | --- |
| Endpoint | `POST /api/v1/users/me/profile-picture` |
| Method | `POST` |
| Content type | `multipart/form-data` |
| Field name | `file` |
| Accepted types | `image/jpeg`, `image/png`, `image/webp` |
| Maximum size | 5 MB (5 242 880 bytes) |
| Success | `201 Created` with `ProfileImageResponse` |
| Failures | `413 file_too_large`, `422 invalid_image`, `401`, `403` |

### 19.2 Example with `FormData`

```ts
// lib/api/upload.ts
const BASE = process.env.NEXT_PUBLIC_API_BASE_URL!;
const MAX_BYTES = 5 * 1024 * 1024;
const ACCEPTED = ["image/jpeg", "image/png", "image/webp"];

export interface ProfileImageResponse {
  profile_picture_url: string;
  content_type: string;
  size_bytes: number;
  uploaded_at: string;
}

export async function uploadAvatar(
  file: File,
  accessToken: string,
): Promise<ProfileImageResponse> {
  // Client-side pre-checks save a round-trip; the server re-validates regardless.
  if (!ACCEPTED.includes(file.type)) throw new Error("Choose a JPG, PNG or WEBP image.");
  if (file.size > MAX_BYTES) throw new Error("Images must be 5 MB or smaller.");

  const form = new FormData();
  form.append("file", file);          // field name must be exactly "file"

  const response = await fetch(`${BASE}/api/v1/users/me/profile-picture`, {
    method: "POST",
    headers: { Authorization: `Bearer ${accessToken}` },
    // Do NOT set Content-Type: the browser adds the multipart boundary itself.
    body: form,
  });

  const envelope = await response.json();
  if (!response.ok) {
    throw Object.assign(new Error(envelope.message), {
      status: response.status,
      code: envelope.meta?.error?.code,
    });
  }
  return envelope.data as ProfileImageResponse;
}
```

### 19.3 Rendering the result

```tsx
const src = data.profile_picture_url.startsWith("http")
  ? data.profile_picture_url
  : `${process.env.NEXT_PUBLIC_API_BASE_URL}${data.profile_picture_url}`;
```

`profile_picture_url` is relative (`/media/...`) when files are stored locally and absolute when an
object store is configured — always normalise as above. Add a cache-busting query
(`?v=${data.uploaded_at}`) so a replaced avatar refreshes.

### 19.4 Upload rules

| Rule | Why |
| --- | --- |
| Never set `Content-Type` manually | The browser must generate the multipart boundary. |
| Field name is `file` | Any other name produces `422 validation_error` with `field: "body.file"`. |
| Validate size and type client-side | Better UX, but the server decides — it reads the file's magic bytes and ignores the declared type. |
| Handle `413` distinctly | It is not a validation error; show "image too large" specifically. |
| Removing an avatar uses `DELETE /users/me/profile-picture` | Uploading a new one already deletes the old file. |

---

## 20. Error Handling

Every failure uses the envelope from [§7](#7-error-response-format). Branch on
`meta.error.code`, never on `message`.

### 400 Bad Request

The request is semantically wrong. In practice you will meet exactly two cases: an unknown filter
field, and a nearby search with no location available.

```json
{
  "success": false,
  "message": "Share your location, or include an address, to search nearby.",
  "data": null,
  "meta": { "request_id": "…", "error": { "code": "location_required", "message": "Share your location, or include an address, to search nearby." } }
}
```

**Handle:** for `location_required`, request `navigator.geolocation` permission and retry with
`latitude`/`longitude`; for `bad_request`, fix the query parameters — it is a bug, not a user error.

### 401 Unauthorized

```json
{
  "success": false,
  "message": "Authentication credentials were not supplied.",
  "data": null,
  "meta": { "request_id": "d0850599-d456-489a-b61c-82157ad406a3", "error": { "code": "unauthorized", "message": "Authentication credentials were not supplied." } }
}
```

**Handle:** if the code is `expired_token`, refresh once and retry the original request. For
`unauthorized`, `invalid_token`, `revoked_token` or `invalid_credentials`, clear tokens and route to
sign-in.

### 403 Forbidden

```json
{
  "success": false,
  "message": "This action requires elevated privileges.",
  "data": null,
  "meta": { "request_id": "867181a3-9347-4719-b3eb-9a874c04a135", "error": { "code": "forbidden", "message": "This action requires elevated privileges." } }
}
```

**Handle:** `forbidden` means the role is insufficient — hide the control rather than showing the
error. `inactive_user` means the account is suspended — render a dedicated screen; refreshing the
token will not help.

### 404 Not Found

```json
{
  "success": false,
  "message": "The requested favourite was not found.",
  "data": null,
  "meta": { "request_id": "baba6f38-9e44-404a-a0df-4a87e332f283", "error": { "code": "not_found", "message": "The requested favourite was not found." } }
}
```

**Handle:** the resource is gone *or* belongs to another account — the API deliberately does not
distinguish. Remove it from local caches and show an empty state. Never retry.

### 409 Conflict

```json
{
  "success": false,
  "message": "An account with this email address already exists.",
  "data": null,
  "meta": { "request_id": "…", "error": { "code": "user_already_exists", "message": "An account with this email address already exists." } }
}
```

Two distinct causes:

| Code | Cause | Handle |
| --- | --- | --- |
| `user_already_exists` / `conflict` | Email or username taken | Attach the message to the offending form field |
| `duplicate_request` | An identical request is still in flight | **Do not retry.** Ignore it — the first request is still producing the answer. |

### 422 Unprocessable Content

```json
{
  "success": false,
  "message": "Request validation failed.",
  "data": null,
  "meta": {
    "request_id": "426103d7-0d65-4f46-8fbf-33e737bf1d51",
    "error": {
      "code": "validation_error",
      "message": "Request validation failed.",
      "details": [
        { "field": "body.title", "message": "Value error, value must not be blank", "type": "value_error" },
        { "field": "body.external_id", "message": "Field required", "type": "missing" }
      ]
    }
  }
}
```

**Handle:** map `details[].field` onto form fields by stripping the `body.` / `query.` / `path.`
prefix:

```ts
export function toFieldErrors(envelope: ErrorEnvelope): Record<string, string> {
  const details = envelope.meta?.error?.details;
  if (!Array.isArray(details)) return {};
  return Object.fromEntries(
    details.map((d) => [d.field.replace(/^(body|query|path)\./, ""), d.message]),
  );
}
```

`weak_password` uses the same `details` shape with `field: "password"` — render every failure as a
checklist.

### 429 Too Many Requests

```json
{
  "success": false,
  "message": "You have reached the limit of 20 request(s) per minute. Retry in 27 second(s).",
  "data": null,
  "meta": { "request_id": "…", "error": { "code": "too_many_requests", "message": "…", "details": { "limit": 20, "window": "minute" } } }
}
```

**Handle:** read `Retry-After` (seconds), disable the action, show a countdown, then re-enable.
Never retry immediately in a loop — you will exhaust the hourly window too.

### 500 Internal Server Error

```json
{
  "success": false,
  "message": "An unexpected error occurred.",
  "data": null,
  "meta": { "request_id": "…", "error": { "code": "internal_error", "message": "An unexpected error occurred." } }
}
```

**Handle:** show a generic failure with the `request_id` visible and a "Try again" button. Never
render the raw message as if it were user guidance. Safe to retry **idempotent** reads once with
backoff; never auto-retry a `POST /chat` or `POST /search`.

### 502 / 503 / 504 — upstream failures

| Status | Codes | Meaning | Handle |
| --- | --- | --- | --- |
| `502` | `ai_provider_error`, `search_provider_error`, `geocoding_error`, `places_error`, `external_service_error` | Provider returned an error | Offer "Try again"; the rest of the app still works |
| `503` | `ai_unavailable`, `search_unavailable`, `maps_unavailable`, `service_unavailable` | Feature not configured or dependency down | Disable that feature's UI; check `/health/dependencies` |
| `504` | `ai_timeout`, `search_timeout`, `geocoding_timeout`, `places_timeout` | Provider too slow | Offer "Try again"; consider suggesting a shorter prompt |

### A single error normaliser

```ts
export interface ApiError extends Error {
  status: number;
  code: string;
  requestId?: string;
  details?: unknown;
}

export async function toApiError(response: Response): Promise<ApiError> {
  const envelope = await response.json().catch(() => null);
  const error = Object.assign(
    new Error(envelope?.message ?? response.statusText ?? "Request failed"),
    {
      status: response.status,
      code: envelope?.meta?.error?.code ?? "internal_error",
      requestId: envelope?.meta?.request_id,
      details: envelope?.meta?.error?.details,
    },
  ) as ApiError;
  return error;
}
```

---

## 21. Best Practices

### 21.1 Retry strategy

| Situation | Retry? | How |
| --- | --- | --- |
| `GET` returning `500`/`502`/`504` | Yes, up to 2 times | Exponential backoff: 500 ms, 1500 ms, with ±20 % jitter |
| `429` | Yes, once | Wait exactly `Retry-After` seconds |
| `401 expired_token` | Yes, once | Refresh, then replay the original request |
| `POST /chat`, `POST /search`, any streaming call | **No** | The user's message is already persisted; a retry duplicates it. Offer a manual "Regenerate". |
| `409 duplicate_request` | **No** | The first request is still running |
| `4xx` other than `401`/`429` | No | The request is wrong; retrying changes nothing |
| Network error / `AbortError` from a user cancel | No | Not a failure |

```ts
async function withRetry<T>(fn: () => Promise<T>, attempts = 3): Promise<T> {
  let lastError: unknown;
  for (let i = 0; i < attempts; i++) {
    try {
      return await fn();
    } catch (error) {
      const err = error as ApiError;
      const retryable = err.status >= 500 || err.status === 429;
      if (!retryable || i === attempts - 1) throw error;
      const base = err.status === 429 ? (err as never as { retryAfter: number }).retryAfter * 1000 : 500 * 3 ** i;
      await new Promise((r) => setTimeout(r, base * (0.8 + Math.random() * 0.4)));
      lastError = error;
    }
  }
  throw lastError;
}
```

### 21.2 Token refresh flow

```
request → 401 expired_token
        → is a refresh already running?
            yes → await it
            no  → POST /auth/refresh (single in-flight promise)
        → store the NEW pair (both tokens rotate)
        → replay the original request once
        → still 401? clear tokens, route to /login
```

```ts
let refreshing: Promise<TokenResponse> | null = null;

async function refreshTokens(): Promise<TokenResponse> {
  // One in-flight refresh only. Refresh tokens are single-use: two concurrent
  // refreshes would revoke each other and sign the user out.
  refreshing ??= (async () => {
    try {
      const res = await fetch(`${BASE}/api/v1/auth/refresh`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ refresh_token: tokenStore.refreshToken }),
      });
      if (!res.ok) throw await toApiError(res);
      const { data } = await res.json();
      tokenStore.set(data);            // persist BOTH tokens
      return data as TokenResponse;
    } finally {
      refreshing = null;
    }
  })();
  return refreshing;
}
```

Refresh **proactively**: schedule a refresh at `expires_in - 60` seconds so the user never sees a
401 at all.

### 21.3 Token storage

| Option | Verdict |
| --- | --- |
| In-memory (React state / module variable) | Safest for the access token; lost on reload |
| `localStorage` | Simple; readable by any XSS. Acceptable for this API, which sets strict security headers, but understand the trade-off |
| `sessionStorage` | Same exposure, cleared per tab |
| Same-site cookie set by a Next.js Route Handler | Best for the refresh token: mark it `httpOnly`, `secure`, `sameSite=lax` and keep the access token in memory |

The backend does not set cookies; if you want cookie storage, your Next.js server layer must do it.

### 21.4 Caching recommendations

| Data | Cache for | Invalidate on |
| --- | --- | --- |
| `GET /users/me`, `/users/me/account` | Session | Profile update, avatar change |
| `GET /health/dependencies` | 5 min | Manual refresh |
| `GET /dashboard` | 60 s | Any chat/search/favourite mutation |
| `GET /chat/conversations` | 30 s | Send, rename, pin, archive, delete |
| `GET /favorites`, `/favorites/categories` | 60 s | Any favourite mutation |
| `GET /search/history`, `/location/history` | 60 s | New search, history delete |
| Chat/search answers | **Never cache client-side** | — |

The server already caches provider responses in Redis; `cached: true` in a response tells you no
upstream call was made. With TanStack Query, key by the full query string
(`["favorites", { q, type, page, page_size, sort_by, sort_order }]`) so filter changes refetch.

### 21.5 Loading states

| Endpoint class | Expected latency | UI |
| --- | --- | --- |
| Reads (`/users/me`, `/favorites`, history) | 50–300 ms | Skeleton rows |
| `/dashboard` | 100–500 ms | Skeleton cards |
| `POST /chat` (buffered) | 1–5 s | Spinner + disabled composer |
| `POST /chat/stream` | First token < 1 s | Stream into a bubble; caret while waiting |
| `POST /search` | 2–8 s | "Searching the web…" then "Writing the answer…" |
| `/location/nearby` | 1–4 s | Map skeleton |
| `/location/geocode` | 200 ms–2 s | Inline spinner in the input |

Prefer streaming for chat and search: perceived latency drops to the time-to-first-token.

### 21.6 Optimistic updates

Safe to apply optimistically (they are idempotent and return the updated resource):

- Pin / unpin — flip `is_pinned`, reconcile from the response
- Archive / restore — move the thread between lists
- Rename — swap the title
- Add / remove favourite — toggle the star (`POST /favorites` is idempotent by design)

Never optimistic: sending a chat message (the reply is generated, not predictable), account closure,
bulk deletes. On failure, roll back and surface `meta.error.message`.

```ts
// Optimistic pin with rollback.
const previous = queryClient.getQueryData(["conversations"]);
queryClient.setQueryData(["conversations"], togglePinned(id));
try {
  await api.put(`/chat/conversations/${id}/pin`, { pinned: true });
} catch (error) {
  queryClient.setQueryData(["conversations"], previous);
  showToast((error as ApiError).message);
}
```

### 21.7 Timeout handling

```ts
export function withTimeout(ms: number, signal?: AbortSignal): AbortSignal {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), ms);
  signal?.addEventListener("abort", () => controller.abort(), { once: true });
  controller.signal.addEventListener("abort", () => clearTimeout(timer), { once: true });
  return controller.signal;
}
```

Suggested client timeouts (server-side upstream timeouts are longer, so be generous):

| Call | Timeout |
| --- | --- |
| Reads, auth | 10 s |
| `/location/geocode`, `/location/search` | 20 s |
| `/location/nearby` | 30 s |
| `POST /chat`, `POST /search` | 60 s |
| Streaming endpoints | **No overall timeout** — instead, fail if no `delta` arrives for 30 s |

### 21.8 Offline handling

- Listen to `navigator.onLine` plus `online`/`offline` events; queue nothing that is not idempotent.
- A failed `fetch` with no `Response` is a network error, not an API error — show "You appear to be
  offline" rather than a server message.
- Cache the last `GET /dashboard`, conversation list and favourites so the shell renders offline.
- On reconnect, refetch the lists; **never** replay a queued `POST /chat` automatically — the user
  may no longer want it.
- Poll `GET /api/v1/health/live` (public, unlimited, dependency-free) to confirm the API is
  reachable before retrying anything.

---

## 22. Frontend Integration Checklist

### 22.1 Authentication flow

```
┌── unauthenticated ──────────────────────────────────────────────┐
│  /register → POST /auth/register → tokens + user  ─┐            │
│  /login    → POST /auth/login    → tokens + user  ─┤            │
└───────────────────────────────────────────────────┼────────────┘
                                                    ▼
                                            store both tokens
                                                    │
                        ┌───────────────────────────┴──────────────┐
                        ▼                                          ▼
             GET /users/me (hydrate)                  schedule refresh at
             GET /health/dependencies                 expires_in − 60 s
             (decide which features to show)
                        │
                        ▼
              any 401 expired_token → POST /auth/refresh → replay once
                        │
                        ▼
              POST /auth/logout (send refresh_token) → clear store → /login
```

- [ ] Registration form validates the password against the four-class policy before submitting
- [ ] Login accepts email **or** username in one field
- [ ] Both tokens are persisted; `expires_in` drives a proactive refresh
- [ ] A single in-flight refresh promise prevents concurrent rotation
- [ ] `403 inactive_user` renders a suspended-account screen, not the login page
- [ ] Logout always clears local state, even if the request fails

### 22.2 App startup sequence

1. Read `NEXT_PUBLIC_API_BASE_URL`; construct the API client.
2. Rehydrate tokens from storage.
3. If a token exists → `GET /api/v1/users/me`. On `401`, refresh once; on failure, clear and treat
   as signed out.
4. `GET /api/v1/health/dependencies` → decide which features to render:
   - `groq.configured === false` → hide chat and AI search
   - `tavily.configured === false` → hide web search
   - `nominatim`/`overpass` unhealthy → hide maps
5. `GET /api/v1/dashboard` for the home screen (authenticated only).
6. Render.

Steps 3–5 can run in parallel; only step 4 gates feature flags.

### 22.3 Initialising the API client

```ts
// lib/api/client.ts
const BASE = process.env.NEXT_PUBLIC_API_BASE_URL!;
const PREFIX = process.env.NEXT_PUBLIC_API_PREFIX ?? "/api/v1";

export interface ApiResponse<T> {
  success: boolean;
  message: string;
  data: T | null;
  meta: Record<string, unknown> & { request_id: string; pagination?: PageMeta };
}

async function request<T>(
  path: string,
  init: RequestInit & { retryOn401?: boolean } = {},
): Promise<ApiResponse<T>> {
  const { retryOn401 = true, ...rest } = init;

  const response = await fetch(`${BASE}${PREFIX}${path}`, {
    ...rest,
    headers: {
      "Content-Type": "application/json",
      ...(tokenStore.accessToken ? { Authorization: `Bearer ${tokenStore.accessToken}` } : {}),
      ...rest.headers,
    },
  });

  if (response.status === 401 && retryOn401 && tokenStore.refreshToken) {
    const envelope = await response.clone().json().catch(() => null);
    if (envelope?.meta?.error?.code === "expired_token") {
      await refreshTokens();
      return request<T>(path, { ...init, retryOn401: false });
    }
  }

  if (!response.ok) throw await toApiError(response);
  return (await response.json()) as ApiResponse<T>;
}

export const api = {
  get:   <T>(p: string) => request<T>(p),
  post:  <T>(p: string, body?: unknown) => request<T>(p, { method: "POST", body: JSON.stringify(body ?? {}) }),
  patch: <T>(p: string, body: unknown) => request<T>(p, { method: "PATCH", body: JSON.stringify(body) }),
  put:   <T>(p: string, body: unknown) => request<T>(p, { method: "PUT", body: JSON.stringify(body) }),
  del:   <T>(p: string, body?: unknown) => request<T>(p, { method: "DELETE", ...(body ? { body: JSON.stringify(body) } : {}) }),
};
```

Note `del` accepts a body — `DELETE /users/me` requires one.

### 22.4 Calling protected endpoints

```ts
const { data: profile } = await api.get<UserResponse>("/users/me");
const { data: dashboard } = await api.get<DashboardSummary>("/dashboard");
const { data: favourites, meta } = await api.get<FavoriteResponse[]>(
  `/favorites?${new URLSearchParams({ page: "1", page_size: "20", type: "business" })}`,
);
console.log(meta.pagination?.total_items);
```

### 22.5 How pagination works

```ts
export function usePaginated<T>(path: string, params: Record<string, string | number | boolean | undefined>) {
  const query = new URLSearchParams(
    Object.entries(params)
      .filter(([, v]) => v !== undefined && v !== "")
      .map(([k, v]) => [k, String(v)]),
  );
  return useQuery({
    queryKey: [path, params],
    queryFn: async () => {
      const res = await api.get<T[]>(`${path}?${query}`);
      return { items: res.data ?? [], pagination: res.meta.pagination! };
    },
    placeholderData: (prev) => prev,   // keeps the table steady between pages
  });
}
```

Drive "Next" from `pagination.has_next`, not from comparing lengths.

### 22.6 How searching works

- **List search** (favourites, conversations, history, admin users) → `?q=` on the list endpoint.
- **AI search** → `POST /search` (or `/search/stream`) with a natural-language `message`.
  - `decision.needs_search` tells you whether the web was used.
  - `results` are the sources; render as citation chips linking to `url`.
  - `cached: true` means it was answered from cache.
  - `location_required: true` means ask for coordinates and retry.

### 22.7 How location search works

```ts
// 1. Get coordinates from the browser (with the user's consent).
const position = await new Promise<GeolocationPosition>((resolve, reject) =>
  navigator.geolocation.getCurrentPosition(resolve, reject, { timeout: 10_000 }),
);

// 2. Search nearby.
const { data } = await api.post<NearbyResponse>("/location/nearby", {
  category: "plumber",
  latitude: position.coords.latitude,
  longitude: position.coords.longitude,
  radius_meters: 3000,
  sort_by: "distance",
  save_location: true,     // remember it for the assistant
});

// 3. Fall back to an address when permission is denied.
const byAddress = await api.post<NearbyResponse>("/location/nearby", {
  category: "plumber",
  address: "Saddar, Karachi",
});
```

With `save_location: true` the coordinates are remembered, so later requests — and the assistant —
can omit them. Clear them from a privacy setting with `DELETE /location/me`.

### 22.8 How AI chat works

1. User types → `POST /chat/stream` with `message` (and `conversation_id` when continuing).
2. `start` gives you `conversation_id`, `title` and `created`. If `created`, insert the thread into
   the sidebar.
3. `delta` fragments append into the assistant bubble.
4. `done` gives the persisted `message_id` and `usage` — reconcile the optimistic bubble with the
   real id.
5. Refresh the conversation list (or patch it locally) so `last_message_at` and `message_count` stay
   accurate.
6. Sidebar actions map to `PATCH` (rename), `PUT …/pin`, `POST …/archive`, `POST …/restore`,
   `DELETE`.

### 22.9 Recommended folder structure

```
src/
├── lib/
│   └── api/
│       ├── client.ts          # fetch wrapper, envelope unwrapping, 401 retry
│       ├── errors.ts          # ApiError, toApiError, toFieldErrors
│       ├── tokens.ts          # token store + refreshTokens()
│       ├── stream.ts          # readSSE()
│       ├── types.ts           # every interface from §23
│       └── endpoints/
│           ├── auth.ts        # register, login, refresh, logout, me, passwords
│           ├── users.ts       # profile, account, avatar, deactivate, close
│           ├── chat.ts        # send, stream, conversations, pin/archive/restore
│           ├── search.ts      # answer, stream, history, statistics
│           ├── location.ts    # geocode, reverse, place search, nearby, history
│           ├── favorites.ts   # add, list, get, update, remove, categories
│           ├── dashboard.ts   # summary
│           ├── admin.ts       # users, statistics
│           └── system.ts      # health, version, dependencies, metrics, cache
├── hooks/
│   ├── useAuth.ts
│   ├── usePaginated.ts
│   ├── useChatStream.ts
│   └── useSearchStream.ts
└── app/                       # Next.js routes
```

One module per tag, one exported function per endpoint, all types imported from `types.ts`. Nothing
outside `lib/api` should call `fetch` directly.

### 22.10 Final checklist

- [ ] Every request goes through the shared client; no bare `fetch` in components
- [ ] Every response is unwrapped from `{ success, message, data, meta }`
- [ ] `meta.request_id` is attached to error reports
- [ ] All list views read `meta.pagination`, never assume page size
- [ ] `sort_by` values come from [§12](#12-sorting); unknown values are silently ignored
- [ ] Filter parameter names match [§11](#11-filtering) exactly — a typo returns `400`
- [ ] Streaming uses `fetch` + `ReadableStream`, never `EventSource`
- [ ] Send buttons are disabled while a request is in flight (avoids `409 duplicate_request`)
- [ ] `429` honours `Retry-After`
- [ ] Avatar upload uses `FormData` with the field name `file` and no manual `Content-Type`
- [ ] Admin UI is gated on `is_superuser`, not on probing `/admin/*`
- [ ] Feature flags come from `GET /health/dependencies`
- [ ] `DELETE /users/me` sends `{ password, confirm: true }`
- [ ] Favourite payloads use `type` and `metadata` (not `favorite_type` / `item_metadata`)
- [ ] Pin request body uses `pinned` (the response field is `is_pinned`)

---

## 23. TypeScript Interfaces

Drop this into `lib/api/types.ts`. Every interface mirrors the backend's OpenAPI schema exactly;
`| null` means the field can be `null`, `?` means it may be omitted from a request.

```ts
/* =========================================================================
 * Queryly API — TypeScript definitions
 * Generated from OpenAPI 3.1 (Queryly 1.0.0, API v1)
 * ========================================================================= */

/* ---------- Primitives ---------- */

export type UUID = string;        // "fecc2c80-888d-4cc7-81a7-0757f6b1d7b3"
export type ISODateTime = string; // "2026-08-03T22:35:19.206952Z"

/* ---------- Envelope ---------- */

export interface APIResponse<T> {
  success: boolean;
  message: string;
  data: T | null;
  meta: ResponseMeta;
}

export interface ResponseMeta {
  request_id: string;
  pagination?: PageMeta;
  [key: string]: unknown;
}

export interface ErrorResponse {
  success: false;
  message: string;
  data: null;
  meta: ErrorMeta;
}

export interface ErrorMeta {
  request_id: string;
  error: ErrorInfo;
  [key: string]: unknown;
}

export interface ErrorInfo {
  code: ErrorCode;
  message: string;
  details?: ErrorDetail[] | Record<string, unknown> | null;
}

export interface ErrorDetail {
  field: string;   // "body.title", "query.page", "path.user_id"
  message: string;
  type: string;    // "missing", "value_error", "weak_password", …
}

/* FastAPI's raw validation error shape, exposed on some 422 responses. */
export interface HTTPValidationError {
  detail: ValidationError[];
}

export interface ValidationError {
  loc: (string | number)[];
  msg: string;
  type: string;
  input?: unknown;
  ctx?: Record<string, unknown>;
}

/* ---------- Pagination ---------- */

export type SortOrder = "asc" | "desc";

export interface PaginationParams {
  page?: number;        // ≥ 1, default 1
  page_size?: number;   // 1–100, default 20
  sort_by?: string;
  sort_order?: SortOrder;
}

export interface PageMeta {
  page: number;
  page_size: number;
  total_items: number;
  total_pages: number;
  has_next: boolean;
  has_previous: boolean;
}

export interface Page<T> {
  items: T[];
  pagination: PageMeta;
}

/* ---------- Enumerations ---------- */

export type ErrorCode =
  | "bad_request" | "validation_error" | "unauthorized" | "forbidden" | "not_found"
  | "conflict" | "rate_limited" | "unprocessable_entity" | "internal_error"
  | "service_unavailable" | "database_error" | "cache_error" | "external_service_error"
  | "invalid_credentials" | "user_already_exists" | "user_not_found" | "weak_password"
  | "invalid_token" | "expired_token" | "revoked_token" | "inactive_user"
  | "invalid_image" | "file_too_large"
  | "search_provider_error" | "search_timeout" | "search_rate_limited"
  | "search_unavailable" | "no_search_results"
  | "geocoding_error" | "geocoding_timeout" | "geocoding_rate_limited"
  | "places_error" | "places_timeout" | "location_required" | "location_not_found"
  | "no_places_found" | "maps_unavailable"
  | "conversation_not_found" | "ai_provider_error" | "ai_timeout" | "ai_rate_limited"
  | "ai_unavailable"
  | "too_many_requests" | "duplicate_request" | "maintenance_failed";

export type HealthStatus = "healthy" | "degraded" | "unhealthy";

export type MessageRole = "system" | "user" | "assistant" | "tool";

export type FavoriteType =
  | "business" | "place" | "property" | "hotel" | "restaurant"
  | "conversation" | "search" | "other";

export type SearchType =
  | "web" | "news" | "technology" | "programming" | "company" | "product"
  | "medical" | "education" | "travel" | "finance" | "sports" | "science"
  | "chat" | "map" | "business" | "property" | "hotel" | "restaurant"
  | "plumber" | "electrician" | "other";

export type PlaceCategory =
  | "plumber" | "electrician" | "mechanic" | "barber" | "salon"
  | "restaurant" | "cafe" | "coffee_shop" | "hotel" | "airbnb"
  | "hospital" | "clinic" | "pharmacy" | "bank" | "atm"
  | "mosque" | "church" | "school" | "university"
  | "shopping_mall" | "supermarket" | "property_agency" | "rental_home"
  | "apartment" | "gym" | "coworking_space" | "petrol_station"
  | "taxi_service" | "bus_stop" | "train_station" | "airport"
  | "police_station" | "government_office" | "post_office";

export type PlaceSortOrder = "relevance" | "distance" | "rating" | "name";

export type MaintenanceTask =
  | "conversations" | "expired_cache" | "search_history" | "logs" | "temporary_files";

export type DecidedBy = "rule" | "model" | "override";

/* =========================================================================
 * Authentication
 * ========================================================================= */

export interface RegisterRequest {
  email: string;          // valid address, ≤ 320
  username: string;       // 3–50, ^[a-zA-Z0-9][a-zA-Z0-9._-]*$
  password: string;       // 8–128, upper + lower + digit + special
  full_name?: string | null;   // 1–120
}

export interface LoginRequest {
  email: string;          // 3–320; email address OR username
  password: string;       // 1–1024
}

export interface RefreshTokenRequest {
  refresh_token: string;  // min length 1
}

export interface LogoutRequest {
  refresh_token?: string | null;
}

export interface ChangePasswordRequest {
  current_password: string;  // 1–1024
  new_password: string;      // 8–128, same policy as registration
}

export interface ForgotPasswordRequest {
  email: string;             // valid address, ≤ 320
}

export interface ResetPasswordRequest {
  token: string;             // min length 1
  new_password: string;      // 8–128
}

export interface TokenResponse {
  access_token: string;
  refresh_token: string;
  token_type: string;        // "bearer"
  expires_in: number;        // seconds, e.g. 1800
  refresh_expires_in: number;// seconds, e.g. 2592000
}

export interface AuthenticatedResponse extends TokenResponse {
  user: CurrentUserResponse;
}

export interface PasswordResetIssued {
  email_sent: boolean;
  expires_in: number;
  reset_token: string | null;   // non-production only
}

export interface OperationResult {
  detail: string;
}

/* =========================================================================
 * Users
 * ========================================================================= */

export interface CurrentUserResponse {
  id: UUID;
  email: string;
  username: string;
  full_name: string | null;
  is_active: boolean;
  is_verified: boolean;
  is_superuser: boolean;
  last_login: ISODateTime | null;
  created_at: ISODateTime;
  updated_at: ISODateTime;
}

export interface UserResponse {
  id: UUID;
  created_at: ISODateTime;
  updated_at: ISODateTime;
  email: string;
  username: string;
  full_name: string | null;
  first_name: string | null;
  last_name: string | null;
  display_name: string;
  bio: string | null;
  profile_picture_url: string | null;
  country: string | null;
  city: string | null;
  timezone: string;          // default "UTC"
  language: string;          // default "en"
  is_active: boolean;
  is_verified: boolean;
  is_superuser: boolean;
  last_login: ISODateTime | null;
  deleted_at: ISODateTime | null;
}

export interface PublicUserResponse {
  username: string;
  display_name: string;
  bio: string | null;
  profile_picture_url: string | null;
  country: string | null;
  city: string | null;
  member_since: ISODateTime;
}

export interface AccountInfoResponse {
  id: UUID;
  email: string;
  username: string;
  is_active: boolean;
  is_verified: boolean;
  is_superuser: boolean;
  is_deleted: boolean;
  timezone: string;
  language: string;
  has_profile_picture: boolean;
  last_login: ISODateTime | null;
  created_at: ISODateTime;
  updated_at: ISODateTime;
  deleted_at: ISODateTime | null;
}

export interface UpdateUserRequest {
  first_name?: string | null;   // 1–60
  last_name?: string | null;    // 1–60
  bio?: string | null;          // ≤ 500
  country?: string | null;      // ISO 3166-1 alpha-2
  city?: string | null;         // 1–100
  timezone?: string | null;     // IANA name, 1–64
  language?: string | null;     // ≤ 10
  username?: string | null;     // 3–50, must be unused
  email?: string | null;        // valid address, must be unused
}

export interface DeleteAccountRequest {
  password: string;             // 8–128
  confirm: boolean;             // must be true
  reason?: string | null;       // ≤ 500
}

export interface ProfileImageResponse {
  profile_picture_url: string;
  content_type: string;         // "image/jpeg" | "image/png" | "image/webp"
  size_bytes: number;
  uploaded_at: ISODateTime;
}

export interface UserStatistics {
  total: number;
  active: number;
  inactive: number;
  verified: number;
  deleted: number;
  superusers: number;
}

/* =========================================================================
 * AI Chat
 * ========================================================================= */

export interface ChatRequest {
  message: string;                 // min length 1
  conversation_id?: UUID | null;
  model?: string | null;           // ≤ 100
  temperature?: number | null;     // 0.0–2.0
  max_tokens?: number | null;      // > 0, ≤ 32768
  title?: string | null;           // 1–255, only used when creating
}

export interface TokenUsageResponse {
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
  estimated: boolean;
}

export interface MessageResponse {
  id: UUID;
  created_at: ISODateTime;
  updated_at: ISODateTime;
  conversation_id: UUID;
  role: MessageRole;
  content: string;
  token_count: number;
}

export interface ChatResponse {
  conversation_id: UUID;
  title: string;
  message: MessageResponse;        // the assistant reply
  user_message: MessageResponse;   // the persisted user message
  model: string;
  usage: TokenUsageResponse;
  finish_reason: string | null;
  latency_ms: number;
  created: boolean;                // true when a new conversation was started
}

export interface ConversationResponse {
  id: UUID;
  created_at: ISODateTime;
  updated_at: ISODateTime;
  user_id: UUID;
  title: string;
  model: string | null;
  message_count: number;
  usage: TokenUsageResponse;
  last_message_at: ISODateTime | null;
  is_pinned: boolean;
  is_archived: boolean;
  archived_at: ISODateTime | null;
}

export interface ConversationDetailResponse extends ConversationResponse {
  messages: MessageResponse[];     // chronological
}

export interface RenameConversationRequest {
  title: string;                   // 1–255
}

export interface ConversationStateRequest {
  pinned: boolean;                 // NOTE: request field is `pinned`
}

export interface ConversationStats {
  conversations: number;
  messages: number;
  total_tokens: number;
  by_role: Partial<Record<MessageRole, number>>;
  archived: number;
  pinned: number;
}

export interface DeletionResult {
  deleted: number;
}

/* ---------- Chat stream events ---------- */

export interface StreamStartEvent {
  event: "start";
  conversation_id: UUID;
  title: string;
  model: string;
  created: boolean;
  user_message_id: UUID;
}

export interface StreamDeltaEvent {
  event: "delta";
  content: string;                 // append verbatim
}

export interface StreamDoneEvent {
  event: "done";
  conversation_id: UUID;
  message_id: UUID;
  model: string;
  usage: TokenUsageResponse;
  finish_reason: string | null;
  latency_ms: number;
}

export interface StreamErrorEvent {
  event: "error";
  code: ErrorCode;
  message: string;
}

export type ChatStreamEvent =
  | StreamStartEvent | StreamDeltaEvent | StreamDoneEvent | StreamErrorEvent;

/* =========================================================================
 * Web Search
 * ========================================================================= */

export interface SearchRequest {
  message: string;                 // 1–500
  conversation_id?: UUID | null;
  force_search?: boolean;          // default false
  search_enabled?: boolean;        // default true
  places_enabled?: boolean;        // default true
  latitude?: number | null;        // -90…90
  longitude?: number | null;       // -180…180
  category?: SearchType | null;
  max_results?: number | null;     // 1–20
  model?: string | null;           // ≤ 100
}

export interface SearchDecision {
  needs_search: boolean;
  category: SearchType;            // default "web"
  query: string;
  reason: string;
  confidence: number;              // 0–1
  decided_by: DecidedBy;
}

export interface SearchResult {
  title: string;
  url: string;
  domain: string;
  snippet: string;
  published_at: ISODateTime | null;
  relevance: number;               // 0–1
  freshness: number;               // 0–1
  authority: number;               // 0–1
  rank_score: number;              // 0–1
  provider: string;                // "tavily"
}

export interface SearchResponse {
  conversation_id: UUID;
  title: string;
  answer: string;
  message: MessageResponse;
  user_message: MessageResponse;
  decision: SearchDecision;
  results: SearchResult[];
  provider: string | null;
  cached: boolean;
  search_duration_ms: number;
  model: string;
  usage: TokenUsageResponse;
  latency_ms: number;
  created: boolean;
  place_intent: PlaceIntent | null;
  places: BusinessResult[];
  center: Coordinates | null;
  location_required: boolean;
}

export interface SearchHistoryResponse {
  id: UUID;
  created_at: ISODateTime;
  updated_at: ISODateTime;
  user_id: UUID;
  conversation_id: UUID | null;
  query: string;
  search_type: SearchType;
  provider: string | null;
  result_count: number;
  duration_ms: number;
  cached: boolean;
}

export interface SearchHistoryStats {
  total: number;
  cached: number;
  by_type: Record<string, number>;
  top_queries: string[];
}

export interface SearchDeletionResult {
  deleted: number;
}

/* ---------- Search stream events ---------- */

export interface DecisionEvent {
  event: "decision";
  decision: SearchDecision;
}

export interface SourcesEvent {
  event: "sources";
  results: SearchResult[];
  provider: string | null;
  cached: boolean;
  duration_ms: number;
}

export interface PlacesEvent {
  event: "places";
  category: PlaceCategory | null;
  center: Coordinates | null;
  results: BusinessResult[];
  provider: string | null;
  cached: boolean;
  duration_ms: number;
}

export interface LocationRequiredEvent {
  event: "location_required";
  category: PlaceCategory | null;
  message: string;
}

export type SearchStreamEvent =
  | LocationRequiredEvent | PlacesEvent | DecisionEvent | SourcesEvent
  | StreamStartEvent | StreamDeltaEvent | StreamDoneEvent | StreamErrorEvent;

/* =========================================================================
 * Maps & Places
 * ========================================================================= */

export interface Coordinates {
  latitude: number;    // -90…90
  longitude: number;   // -180…180
}

export interface GeocodeRequest {
  address: string;                 // 2–500
  country_code?: string | null;    // ^[A-Za-z]{2}$
  limit?: number;                  // 1–10, default 1
}

export interface ReverseGeocodeRequest {
  latitude: number;
  longitude: number;
}

export interface PlaceSearchRequest {
  query: string;                   // 2–500
  latitude?: number | null;
  longitude?: number | null;
  country_code?: string | null;    // ^[A-Za-z]{2}$
  limit?: number;                  // 1–20, default 5
}

export interface NearbySearchRequest {
  category?: PlaceCategory | null;
  keyword?: string | null;         // ≤ 200
  latitude?: number | null;
  longitude?: number | null;
  address?: string | null;         // ≤ 500
  radius_meters?: number;          // 50–50000, default 3000
  limit?: number;                  // 1–100, default 20
  open_now?: boolean;              // default false
  sort_by?: PlaceSortOrder;        // default "relevance"
  save_location?: boolean;         // default true
}

export interface LocationResponse {
  display_name: string;
  latitude: number;
  longitude: number;
  address: string | null;
  city: string | null;
  state: string | null;
  country: string | null;
  country_code: string | null;
  postal_code: string | null;
  place_type: string | null;
  osm_url: string | null;
  provider: string;                // "nominatim"
  cached: boolean;
}

export interface OpeningHours {
  raw: string;                     // e.g. "Mo-Sa 09:00-21:00"
  open_now: boolean | null;
}

export interface BusinessResult {
  name: string;
  category: PlaceCategory;
  osm_type: string;                // "node" | "way" | "relation"
  osm_id: number;
  latitude: number;
  longitude: number;
  address: string | null;
  city: string | null;
  distance_meters: number;
  osm_url: string;
  phone: string | null;
  website: string | null;
  opening_hours: OpeningHours | null;
  rating: number | null;           // 0–5, usually null
  completeness: number;            // 0–1
  popularity: number;              // 0–1
  rank_score: number;              // 0–1
  tags: Record<string, string>;
}

export interface NearbyResponse {
  category: PlaceCategory | null;
  center: Coordinates;
  radius_meters: number;
  location: LocationResponse | null;
  results: BusinessResult[];
  total: number;
  provider: string;                // "overpass"
  cached: boolean;
  duration_ms: number;
}

export interface PlaceIntent {
  needs_places: boolean;
  category: PlaceCategory | null;
  keyword: string | null;
  radius_meters: number | null;
  reason: string;
  confidence: number;              // 0–1
  decided_by: DecidedBy;
}

export interface UserLocation {
  latitude: number | null;
  longitude: number | null;
  updated_at: ISODateTime | null;
  city: string | null;
  country: string | null;
}

export interface LocationHistoryResponse {
  id: UUID;
  created_at: ISODateTime;
  updated_at: ISODateTime;
  user_id: UUID;
  conversation_id: UUID | null;
  query: string;
  search_type: string;
  latitude: number | null;
  longitude: number | null;
  radius_meters: number | null;
  provider: string | null;
  result_count: number;
  duration_ms: number;
  cached: boolean;
}

export interface LocationHistoryStats {
  total: number;
  cached: number;
  by_category: Record<string, number>;
  top_queries: string[];
}

export interface LocationDeletionResult {
  deleted: number;
}

/* =========================================================================
 * Favourites
 * ========================================================================= */

export interface AddFavoriteRequest {
  title: string;                   // 1–255
  type?: FavoriteType;             // default "other"
  external_id: string;             // 1–255
  metadata?: Record<string, unknown>;
}

export interface UpdateFavoriteRequest {
  title?: string | null;           // 1–255
  metadata?: Record<string, unknown> | null;
}

export interface FavoriteResponse {
  id: UUID;
  created_at: ISODateTime;
  updated_at: ISODateTime;
  user_id: UUID;
  title: string;
  type: FavoriteType;
  external_id: string;
  metadata: Record<string, unknown>;
}

export interface FavoriteCategoryCount {
  type: FavoriteType;
  label: string;
  count: number;
}

export interface FavoriteStats {
  total: number;
  categories: FavoriteCategoryCount[];
}

export interface FavoriteDeletionResult {
  deleted: number;
}

/* =========================================================================
 * Dashboard
 * ========================================================================= */

export interface ChatSummary {
  total: number;
  archived: number;
  pinned: number;
  messages: number;
  messages_sent: number;
}

export interface SearchUsageSummary {
  total: number;
  web: number;
  map: number;
  cached: number;
  cache_hit_rate: number;          // 0–1
  by_type: Record<string, number>;
}

export interface FavoriteSummary {
  total: number;
  by_type: Record<string, number>;
}

export interface AIUsageSummary {
  total_tokens: number;
  conversations: number;
  average_tokens_per_conversation: number;
}

export interface ActivityEntry {
  kind: "conversation" | "search";
  title: string;
  reference: string;               // id of the underlying record
  occurred_at: ISODateTime;
  details: Record<string, unknown>;
}

export interface DashboardSummary {
  chats: ChatSummary;
  searches: SearchUsageSummary;
  favorites: FavoriteSummary;
  ai_usage: AIUsageSummary;
  recent_activity: ActivityEntry[];
  since: ISODateTime;
  generated_at: ISODateTime;
}

/* =========================================================================
 * Administration
 * ========================================================================= */

export interface AdminUserDetail {
  id: UUID;
  email: string;
  username: string;
  display_name: string;
  is_active: boolean;
  is_verified: boolean;
  is_superuser: boolean;
  is_deleted: boolean;
  last_login: ISODateTime | null;
  created_at: ISODateTime;
  deleted_at: ISODateTime | null;
  conversations: number;
  messages: number;
  searches: number;
  favorites: number;
  total_tokens: number;
}

export interface AdminActionResult {
  user: AdminUserDetail;
  action: string;
}

export interface PlatformStatistics {
  users: UserStatistics;
  conversations: number;
  messages: number;
  searches: number;
  favorites: number;
  requests: number;                // this worker only
  cache: Record<string, unknown>;  // this worker only
  uptime_seconds: number;
}

export interface DatabaseStatistics {
  healthy: boolean;
  latency_ms: number | null;
  host: string;
  pool: Record<string, unknown>;
  tables: Record<string, number>;
  rows: number;
}

/* =========================================================================
 * System, Health & Operations
 * ========================================================================= */

export interface ServiceInfo {
  app_name: string;
  version: string;
  environment: string;
  description: string;
  docs_url: string | null;
  health_url: string;
}

export interface VersionInfo {
  app_name: string;
  version: string;
  api_version: string;
  environment: string;
  python_version: string;
}

export interface ComponentHealth {
  name: string;
  status: HealthStatus;
  latency_ms: number | null;
  details: Record<string, unknown>;
}

export interface HealthCheck {
  status: HealthStatus;
  app_name: string;
  version: string;
  environment: string;
  uptime_seconds: number;
  timestamp: ISODateTime;
  components: ComponentHealth[];
}

export interface LivenessCheck {
  status: HealthStatus;
  timestamp: ISODateTime;
}

export interface DependencyStatus {
  name: string;                    // "database" | "redis" | "groq" | "tavily" | "nominatim" | "overpass"
  kind: string;                    // "datastore" | "ai" | "search" | "maps"
  configured: boolean;
  healthy: boolean;
  latency_ms: number | null;
  endpoint: string | null;
  details: Record<string, unknown>;
}

export interface DependencyReport {
  status: HealthStatus;
  checked_at: ISODateTime;
  required: DependencyStatus[];
  optional: DependencyStatus[];
}

export interface SystemHealthReport {
  status: string;                  // "healthy" | "degraded" | "unhealthy"
  version: string;
  environment: string;
  uptime_seconds: number;
  components: Record<string, unknown>[];
  database: Record<string, unknown>;
  redis: Record<string, unknown>;
  upstreams: Record<string, unknown>;
  requests: Record<string, unknown>;
  cache: Record<string, unknown>;
  http: Record<string, unknown>;
}

export interface RequestMetrics {
  total: number;
  per_second: number;
  client_errors: number;
  server_errors: number;
  by_status_class: Record<string, number>;
  slow: number;
  duration: Record<string, unknown>;        // count, mean, p50, p95, p99, max (ms)
  slowest_recent: Record<string, unknown>[];
  endpoints: Record<string, unknown>;
}

export interface CacheMetrics {
  hits: number;
  misses: number;
  lookups: number;
  hit_rate: number;                // 0–1
  miss_rate: number;               // 0–1
  writes: number;
  invalidations: number;
  errors: number;
  namespaces: Record<string, unknown>;
}

export interface MetricsResponse {
  uptime_seconds: number;
  requests: RequestMetrics;
  cache: CacheMetrics;
  upstreams: Record<string, unknown>;
  rate_limiting: Record<string, unknown>;
  streaming: Record<string, unknown>;
  background_tasks: Record<string, unknown>;
}

export interface CacheNamespaceReport {
  entries: number;
  ttl_seconds: number | null;
  error: string | null;
}

export interface CacheReport {
  enabled: boolean;
  default_ttl_seconds: number;
  namespaces: Record<string, CacheNamespaceReport>;
  effectiveness: CacheMetrics;
  redis: Record<string, unknown>;
  in_flight_requests: number;
}

export interface CachePurgeRequest {
  namespace?: string | null;       // ≤ 64; omit to clear everything
}

export interface CachePurgeResult {
  removed: number;
  namespace: string;
}

export interface MaintenanceRequest {
  tasks?: MaintenanceTask[] | null;
  wait?: boolean;                  // default false
}

export interface MaintenanceTaskResult {
  task: string;
  removed: number;
  duration_ms: number;
  skipped: string | null;
  error: string | null;
}

export interface MaintenanceResponse {
  scheduled: boolean;
  removed: number;
  tasks: MaintenanceTaskResult[];
  failed: string[];
}

/* =========================================================================
 * Query-parameter shapes
 * ========================================================================= */

export interface ListFavoritesQuery extends PaginationParams {
  type?: FavoriteType;
  q?: string;                      // ≤ 200
}

export interface RemoveFavoritesQuery {
  type?: FavoriteType;
  external_id?: string;            // ≤ 255
}

export interface ListConversationsQuery extends PaginationParams {
  q?: string;                      // ≤ 200
  archived?: boolean;
  pinned?: boolean;
}

export interface ListHistoryQuery extends PaginationParams {
  q?: string;                      // ≤ 200
  provider?: string;               // ≤ 50
  cached?: boolean;
  since?: ISODateTime;
  until?: ISODateTime;
}

export interface ListUsersQuery extends PaginationParams {
  q?: string;                      // ≤ 200
  is_active?: boolean;
  is_verified?: boolean;
  is_superuser?: boolean;
  include_deleted?: boolean;       // default false
}

/* =========================================================================
 * Endpoint → type map (handy for a typed client)
 * ========================================================================= */

export interface Endpoints {
  "POST /auth/register":                        { body: RegisterRequest;        response: AuthenticatedResponse };
  "POST /auth/login":                           { body: LoginRequest;           response: AuthenticatedResponse };
  "POST /auth/refresh":                         { body: RefreshTokenRequest;    response: TokenResponse };
  "POST /auth/logout":                          { body: LogoutRequest;          response: OperationResult };
  "GET  /auth/me":                              { response: CurrentUserResponse };
  "POST /auth/change-password":                 { body: ChangePasswordRequest;  response: OperationResult };
  "POST /auth/forgot-password":                 { body: ForgotPasswordRequest;  response: PasswordResetIssued };
  "POST /auth/reset-password":                  { body: ResetPasswordRequest;   response: OperationResult };

  "GET    /users":                              { query: ListUsersQuery;        response: UserResponse[] };
  "GET    /users/statistics":                   { response: Record<string, number> };
  "GET    /users/me":                           { response: UserResponse };
  "PATCH  /users/me":                           { body: UpdateUserRequest;      response: UserResponse };
  "DELETE /users/me":                           { body: DeleteAccountRequest;   response: OperationResult };
  "GET    /users/me/account":                   { response: AccountInfoResponse };
  "POST   /users/me/deactivate":                { response: OperationResult };
  "POST   /users/me/profile-picture":           { body: FormData;               response: ProfileImageResponse };
  "DELETE /users/me/profile-picture":           { response: UserResponse };
  "GET    /users/{user_id}":                    { response: PublicUserResponse };
  "POST   /users/{user_id}/reactivate":         { response: UserResponse };

  "POST   /chat":                               { body: ChatRequest;            response: ChatResponse };
  "POST   /chat/stream":                        { body: ChatRequest;            response: ChatStreamEvent };
  "GET    /chat/conversations":                 { query: ListConversationsQuery; response: ConversationResponse[] };
  "DELETE /chat/conversations":                 { response: DeletionResult };
  "GET    /chat/conversations/statistics":      { response: ConversationStats };
  "GET    /chat/conversations/{id}":            { query: PaginationParams;      response: ConversationDetailResponse };
  "PATCH  /chat/conversations/{id}":            { body: RenameConversationRequest; response: ConversationResponse };
  "DELETE /chat/conversations/{id}":            { response: DeletionResult };
  "POST   /chat/conversations/{id}/archive":    { response: ConversationResponse };
  "PUT    /chat/conversations/{id}/pin":        { body: ConversationStateRequest;  response: ConversationResponse };
  "POST   /chat/conversations/{id}/restore":    { response: ConversationResponse };

  "POST   /search":                             { body: SearchRequest;          response: SearchResponse };
  "POST   /search/stream":                      { body: SearchRequest;          response: SearchStreamEvent };
  "GET    /search/history":                     { query: ListHistoryQuery;      response: SearchHistoryResponse[] };
  "DELETE /search/history":                     { response: SearchDeletionResult };
  "GET    /search/history/statistics":          { response: SearchHistoryStats };
  "DELETE /search/history/{entry_id}":          { response: null };

  "POST   /location/geocode":                   { body: GeocodeRequest;         response: LocationResponse[] };
  "POST   /location/reverse-geocode":           { body: ReverseGeocodeRequest;  response: LocationResponse };
  "POST   /location/search":                    { body: PlaceSearchRequest;     response: LocationResponse[] };
  "POST   /location/nearby":                    { body: NearbySearchRequest;    response: NearbyResponse };
  "GET    /location/me":                        { response: UserLocation };
  "DELETE /location/me":                        { response: UserLocation };
  "GET    /location/history":                   { query: ListHistoryQuery;      response: LocationHistoryResponse[] };
  "DELETE /location/history":                   { response: LocationDeletionResult };
  "GET    /location/history/statistics":        { response: LocationHistoryStats };
  "DELETE /location/history/{entry_id}":        { response: null };

  "POST   /favorites":                          { body: AddFavoriteRequest;     response: FavoriteResponse };
  "GET    /favorites":                          { query: ListFavoritesQuery;    response: FavoriteResponse[] };
  "DELETE /favorites":                          { query: RemoveFavoritesQuery;  response: FavoriteDeletionResult };
  "GET    /favorites/categories":               { response: FavoriteStats };
  "GET    /favorites/{favorite_id}":            { response: FavoriteResponse };
  "PATCH  /favorites/{favorite_id}":            { body: UpdateFavoriteRequest;  response: FavoriteResponse };
  "DELETE /favorites/{favorite_id}":            { response: null };

  "GET /dashboard":                             { response: DashboardSummary };

  "GET    /admin/users":                        { query: ListUsersQuery;        response: UserResponse[] };
  "GET    /admin/users/statistics":             { response: UserStatistics };
  "GET    /admin/users/{user_id}":              { response: AdminUserDetail };
  "DELETE /admin/users/{user_id}":              { response: AdminActionResult };
  "POST   /admin/users/{user_id}/disable":      { response: AdminActionResult };
  "POST   /admin/users/{user_id}/enable":       { response: AdminActionResult };
  "GET    /admin/statistics":                   { response: PlatformStatistics };
  "GET    /admin/statistics/database":          { response: DatabaseStatistics };
  "GET    /admin/statistics/cache":             { response: Record<string, unknown> };
  "GET    /admin/statistics/redis":             { response: Record<string, unknown> };

  "GET    /system/health":                      { response: SystemHealthReport };
  "GET    /system/metrics":                     { response: MetricsResponse };
  "DELETE /system/metrics":                     { response: MetricsResponse };
  "GET    /system/cache":                       { response: CacheReport };
  "DELETE /system/cache":                       { body: CachePurgeRequest;      response: CachePurgeResult };
  "POST   /system/maintenance":                 { body: MaintenanceRequest;     response: MaintenanceResponse };

  "GET /health":                                { response: HealthCheck };
  "GET /health/live":                           { response: LivenessCheck };
  "GET /health/ready":                          { response: HealthCheck };
  "GET /health/dependencies":                   { response: DependencyReport };
  "GET /version":                               { response: VersionInfo };
}
```

---

## 24. Enumerations

### `FavoriteType` (8)

`business` · `place` · `property` · `hotel` · `restaurant` · `conversation` · `search` · `other`

### `SearchType` (21)

`web` · `news` · `technology` · `programming` · `company` · `product` · `medical` · `education` ·
`travel` · `finance` · `sports` · `science` · `chat` · `map` · `business` · `property` · `hotel` ·
`restaurant` · `plumber` · `electrician` · `other`

`map`, `business`, `property`, `hotel`, `restaurant`, `plumber` and `electrician` are recorded in the
**location** history; every other value is recorded in the **web-search** history. The two sets are
disjoint, which is why clearing one history never empties the other.

### `PlaceCategory` (34)

| Group | Values |
| --- | --- |
| Trades & services | `plumber`, `electrician`, `mechanic`, `barber`, `salon` |
| Food & drink | `restaurant`, `cafe`, `coffee_shop` |
| Stay | `hotel`, `airbnb` |
| Health | `hospital`, `clinic`, `pharmacy` |
| Money | `bank`, `atm` |
| Worship | `mosque`, `church` |
| Education | `school`, `university` |
| Retail | `shopping_mall`, `supermarket` |
| Property | `property_agency`, `rental_home`, `apartment` |
| Work & fitness | `gym`, `coworking_space` |
| Transport | `petrol_station`, `taxi_service`, `bus_stop`, `train_station`, `airport` |
| Civic | `police_station`, `government_office`, `post_office` |

### `PlaceSortOrder` (4)

`relevance` (default — blends distance, completeness and popularity) · `distance` · `rating` · `name`

### `MessageRole` (4)

`system` · `user` · `assistant` · `tool`

### `HealthStatus` (3)

`healthy` · `degraded` · `unhealthy`

### `SortOrder` (2)

`asc` · `desc`

### `MaintenanceTask` (5)

`conversations` · `expired_cache` · `search_history` · `logs` · `temporary_files`

### `ErrorCode` (46)

See the full catalogue in [§7](#7-error-response-format).

---

## Appendix: Endpoint Index

| # | Method | Route | Auth | Section |
| --- | --- | --- | --- | --- |
| 1 | `GET` | `/` | None | [Service & Meta](#171-service--meta) |
| 2 | `GET` | `/api/v1` | None | [Service & Meta](#171-service--meta) |
| 3 | `GET` | `/api/v1/version` | None | [Service & Meta](#171-service--meta) |
| 4 | `GET` | `/api/v1/health` | None | [Health](#172-health) |
| 5 | `GET` | `/api/v1/health/live` | None | [Health](#172-health) |
| 6 | `GET` | `/api/v1/health/ready` | None | [Health](#172-health) |
| 7 | `GET` | `/api/v1/health/dependencies` | None | [Health](#172-health) |
| 8 | `POST` | `/api/v1/auth/register` | None | [Authentication](#173-authentication) |
| 9 | `POST` | `/api/v1/auth/login` | None | [Authentication](#173-authentication) |
| 10 | `POST` | `/api/v1/auth/refresh` | None | [Authentication](#173-authentication) |
| 11 | `POST` | `/api/v1/auth/logout` | Token | [Authentication](#173-authentication) |
| 12 | `GET` | `/api/v1/auth/me` | Token | [Authentication](#173-authentication) |
| 13 | `POST` | `/api/v1/auth/change-password` | Active | [Authentication](#173-authentication) |
| 14 | `POST` | `/api/v1/auth/forgot-password` | None | [Authentication](#173-authentication) |
| 15 | `POST` | `/api/v1/auth/reset-password` | None | [Authentication](#173-authentication) |
| 16 | `GET` | `/api/v1/users` | Superuser | [Users](#174-users) |
| 17 | `GET` | `/api/v1/users/statistics` | Superuser | [Users](#174-users) |
| 18 | `GET` | `/api/v1/users/me` | Token | [Users](#174-users) |
| 19 | `PATCH` | `/api/v1/users/me` | Active | [Users](#174-users) |
| 20 | `DELETE` | `/api/v1/users/me` | Active | [Users](#174-users) |
| 21 | `GET` | `/api/v1/users/me/account` | Token | [Users](#174-users) |
| 22 | `POST` | `/api/v1/users/me/deactivate` | Active | [Users](#174-users) |
| 23 | `POST` | `/api/v1/users/me/profile-picture` | Active | [Users](#174-users) |
| 24 | `DELETE` | `/api/v1/users/me/profile-picture` | Active | [Users](#174-users) |
| 25 | `GET` | `/api/v1/users/{user_id}` | Active | [Users](#174-users) |
| 26 | `POST` | `/api/v1/users/{user_id}/reactivate` | Superuser | [Users](#174-users) |
| 27 | `POST` | `/api/v1/chat` | Active | [AI Chat](#175-ai-chat) |
| 28 | `POST` | `/api/v1/chat/stream` | Active | [AI Chat](#175-ai-chat) |
| 29 | `GET` | `/api/v1/chat/conversations` | Active | [AI Chat](#175-ai-chat) |
| 30 | `DELETE` | `/api/v1/chat/conversations` | Active | [AI Chat](#175-ai-chat) |
| 31 | `GET` | `/api/v1/chat/conversations/statistics` | Active | [AI Chat](#175-ai-chat) |
| 32 | `GET` | `/api/v1/chat/conversations/{conversation_id}` | Active | [AI Chat](#175-ai-chat) |
| 33 | `PATCH` | `/api/v1/chat/conversations/{conversation_id}` | Active | [AI Chat](#175-ai-chat) |
| 34 | `DELETE` | `/api/v1/chat/conversations/{conversation_id}` | Active | [AI Chat](#175-ai-chat) |
| 35 | `POST` | `/api/v1/chat/conversations/{conversation_id}/archive` | Active | [AI Chat](#175-ai-chat) |
| 36 | `PUT` | `/api/v1/chat/conversations/{conversation_id}/pin` | Active | [AI Chat](#175-ai-chat) |
| 37 | `POST` | `/api/v1/chat/conversations/{conversation_id}/restore` | Active | [AI Chat](#175-ai-chat) |
| 38 | `POST` | `/api/v1/search` | Active | [Web Search](#176-web-search) |
| 39 | `POST` | `/api/v1/search/stream` | Active | [Web Search](#176-web-search) |
| 40 | `GET` | `/api/v1/search/history` | Active | [Web Search](#176-web-search) |
| 41 | `DELETE` | `/api/v1/search/history` | Active | [Web Search](#176-web-search) |
| 42 | `GET` | `/api/v1/search/history/statistics` | Active | [Web Search](#176-web-search) |
| 43 | `DELETE` | `/api/v1/search/history/{entry_id}` | Active | [Web Search](#176-web-search) |
| 44 | `POST` | `/api/v1/location/geocode` | Active | [Maps & Places](#177-maps--places) |
| 45 | `POST` | `/api/v1/location/reverse-geocode` | Active | [Maps & Places](#177-maps--places) |
| 46 | `POST` | `/api/v1/location/search` | Active | [Maps & Places](#177-maps--places) |
| 47 | `POST` | `/api/v1/location/nearby` | Active | [Maps & Places](#177-maps--places) |
| 48 | `GET` | `/api/v1/location/me` | Active | [Maps & Places](#177-maps--places) |
| 49 | `DELETE` | `/api/v1/location/me` | Active | [Maps & Places](#177-maps--places) |
| 50 | `GET` | `/api/v1/location/history` | Active | [Maps & Places](#177-maps--places) |
| 51 | `DELETE` | `/api/v1/location/history` | Active | [Maps & Places](#177-maps--places) |
| 52 | `GET` | `/api/v1/location/history/statistics` | Active | [Maps & Places](#177-maps--places) |
| 53 | `DELETE` | `/api/v1/location/history/{entry_id}` | Active | [Maps & Places](#177-maps--places) |
| 54 | `POST` | `/api/v1/favorites` | Active | [Favourites](#178-favourites) |
| 55 | `GET` | `/api/v1/favorites` | Active | [Favourites](#178-favourites) |
| 56 | `DELETE` | `/api/v1/favorites` | Active | [Favourites](#178-favourites) |
| 57 | `GET` | `/api/v1/favorites/categories` | Active | [Favourites](#178-favourites) |
| 58 | `GET` | `/api/v1/favorites/{favorite_id}` | Active | [Favourites](#178-favourites) |
| 59 | `PATCH` | `/api/v1/favorites/{favorite_id}` | Active | [Favourites](#178-favourites) |
| 60 | `DELETE` | `/api/v1/favorites/{favorite_id}` | Active | [Favourites](#178-favourites) |
| 61 | `GET` | `/api/v1/dashboard` | Active | [Dashboard](#179-dashboard) |
| 62 | `GET` | `/api/v1/admin/users` | Superuser | [Administration](#1710-administration) |
| 63 | `GET` | `/api/v1/admin/users/statistics` | Superuser | [Administration](#1710-administration) |
| 64 | `GET` | `/api/v1/admin/users/{user_id}` | Superuser | [Administration](#1710-administration) |
| 65 | `DELETE` | `/api/v1/admin/users/{user_id}` | Superuser | [Administration](#1710-administration) |
| 66 | `POST` | `/api/v1/admin/users/{user_id}/disable` | Superuser | [Administration](#1710-administration) |
| 67 | `POST` | `/api/v1/admin/users/{user_id}/enable` | Superuser | [Administration](#1710-administration) |
| 68 | `GET` | `/api/v1/admin/statistics` | Superuser | [Administration](#1710-administration) |
| 69 | `GET` | `/api/v1/admin/statistics/database` | Superuser | [Administration](#1710-administration) |
| 70 | `GET` | `/api/v1/admin/statistics/cache` | Superuser | [Administration](#1710-administration) |
| 71 | `GET` | `/api/v1/admin/statistics/redis` | Superuser | [Administration](#1710-administration) |
| 72 | `GET` | `/api/v1/system/health` | None | [Operations](#1711-operations) |
| 73 | `GET` | `/api/v1/system/metrics` | Superuser | [Operations](#1711-operations) |
| 74 | `DELETE` | `/api/v1/system/metrics` | Superuser | [Operations](#1711-operations) |
| 75 | `GET` | `/api/v1/system/cache` | Superuser | [Operations](#1711-operations) |
| 76 | `DELETE` | `/api/v1/system/cache` | Superuser | [Operations](#1711-operations) |
| 77 | `POST` | `/api/v1/system/maintenance` | Superuser | [Operations](#1711-operations) |

**77 operations across 61 paths** — the complete surface of Queryly v1.

---

*This document matches the OpenAPI schema served at `GET /openapi.json`. When the two ever
disagree, the OpenAPI document is authoritative and this file should be corrected.*






