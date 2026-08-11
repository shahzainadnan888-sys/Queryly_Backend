# Queryly API

Version 1.0.0 · base path `/api/v1`

Queryly is a property platform for six Pakistani cities: a searchable catalogue,
an assistant that answers questions about it in plain English, viewing bookings,
and the support machinery around all three.

This document is regenerated from the running application. The endpoint
reference and schema appendix come from the OpenAPI document the app serves at
`/openapi.json`, so neither can describe something the code does not do. The
chapters before them are written by hand, because *why* a rule exists is not
something a schema can carry.

**Interactive documentation**

| What | Where |
| --- | --- |
| Swagger UI | `/docs` |
| ReDoc | `/redoc` |
| OpenAPI document | `/openapi.json` |

---

## Contents

- [What the API covers](#what-the-api-covers)
- [Response envelope](#response-envelope)
- [Errors](#errors)
- [Authentication](#authentication-flow)
- [Registration and sign-in](#registration-and-sign-in)
- [Changing an email address](#changing-an-email-address)
- [Resetting a password](#resetting-a-password)
- [The email system](#the-email-system)
  - [Architecture](#architecture)
  - [Every message the platform sends](#every-message-the-platform-sends)
  - [Background delivery](#background-delivery)
  - [The Mailjet transport](#the-mailjet-transport)
  - [Rendering](#rendering)
  - [The delivery log](#the-delivery-log)
  - [Re-engagement campaigns](#re-engagement-campaigns)
  - [Login alerts and device recognition](#login-alerts-and-device-recognition)
  - [Security model for tokens](#security-model-for-tokens)
- [Rate limiting](#rate-limiting)
- [Pagination](#pagination)
- [Environment variables](#environment-variables)
- [Endpoint reference](#endpoint-reference)
- [Schema appendix](#schema-appendix)

---

## What the API covers

**140 operations** across 21 groups. Every one is documented in the
[endpoint reference](#endpoint-reference); this is the map.

| Module | Base path | What it does |
| --- | --- | --- |
| [Authentication](#authentication) | `/api/v1/auth` | Register, sign in, confirm an address, rotate tokens, sign out, passwords, sessions |
| [Users](#users) | `/api/v1/users` | Own profile, account state, profile picture, public profiles, admin search |
| [Properties](#properties) | `/api/v1/properties` | Catalogue listing, facets, full-text search, recommendations, photographs, enquiries |
| [Property Visits](#property-visits) | `/api/v1/visits` | Booking a viewing, rescheduling, cancelling |
| [AI Chat](#ai-chat) | `/api/v1/chat` | Messages, SSE streaming, conversations, transcripts, regeneration, editing |
| [Web Search](#web-search) | `/api/v1/search` | AI web search, streaming, search history |
| [Maps & Places](#maps--places) | `/api/v1/location` | Geocoding, reverse geocoding, nearby businesses, location history |
| [Favourites](#favourites) | `/api/v1/favorites` | Saved places, searches and conversations |
| [Dashboard](#dashboard) | `/api/v1/dashboard` | One aggregated summary for the signed-in user |
| [Notifications](#notifications) | `/api/v1/notifications` | Listing, unread counts, marking read, preferences |
| [Activity](#activity) | `/api/v1/activity` | What the account has been doing |
| [Settings](#settings) | `/api/v1/settings`, `/api/v1/onboarding`, `/api/v1/app` | Appearance and locale preferences, onboarding state, client config |
| [Uploads](#uploads) | `/api/v1/upload` | Avatar and attachment upload, deletion by key |
| [Image Generation](#image-generation) | `/api/v1/images` | Generating images and reading their jobs |
| [Customer Support](#customer-support) | `/api/v1/support` | FAQs, tickets, replies, complaints, refunds, escalation |
| [Company](#company) | `/api/v1/company` | Public company profile and offices |
| [Administration](#administration) | `/api/v1/admin` | Accounts, platform statistics, delivery log, campaigns |
| [System](#system) · [Health](#health) · [Meta](#meta) | `/api/v1/system`, `/api/v1/health` | Metrics, cache state, probes, version |
| [Operations](#operations) | `/api/v1/system` | Maintenance tasks |

Everything except registration, sign-in, token refresh, the password-reset pair,
the public company profile, the health probes and the catalogue read endpoints
requires a bearer token. Each endpoint states its own requirement.

## Response envelope

Every response — success or failure — has the same four keys. A client never
has to branch on shape, only on `success`.

```json
{
  "success": true,
  "message": "Signed in successfully.",
  "data": { },
  "meta": { "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11" }
}
```

| Key | Type | Meaning |
| --- | --- | --- |
| `success` | boolean | Whether the request succeeded. |
| `message` | string | A sentence suitable for showing a user. |
| `data` | object \| array \| null | The payload. `null` on every error. |
| `meta` | object | `request_id`, timing, `pagination` on listings, `error` on failures. |

In the endpoint reference below, the **Body** column names the model that
arrives in `data`, not the envelope around it.

## Errors

A failure carries the same envelope with `success: false`, `data: null`, and a
machine-readable code under `meta.error`.

```json
{
  "success": false,
  "message": "An account with this email address already exists.",
  "data": null,
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
    "error": {
      "code": "user_already_exists",
      "message": "An account with this email address already exists."
    }
  }
}
```

Branch on `meta.error.code`, never on `message` — the wording is written for
people and will change.

| Status | Typical codes | When |
| --- | --- | --- |
| `400` | `bad_request` | The request was understood and refused. |
| `401` | `invalid_credentials`, `invalid_token`, `revoked_token` | No usable credential. |
| `403` | `forbidden`, `inactive_user` | Authenticated, not allowed. |
| `404` | `not_found`, `user_not_found`, `property_not_found`, `ticket_not_found` | Missing, or not yours. |
| `409` | `user_already_exists`, `conflict`, `ticket_closed` | State prevents it. |
| `413` | `file_too_large` | Upload exceeds the cap. |
| `422` | `validation_error`, `weak_password` | The body failed validation. |
| `429` | `too_many_requests` | A limit applied; see `Retry-After`. |
| `503` | `service_unavailable` | A dependency is down. |

> **Note on `422`.** The generated OpenAPI document declares FastAPI's stock
> `HTTPValidationError` for validation failures. The application installs its
> own handler, so what actually arrives is the standard error envelope above,
> with `meta.error.code` of `validation_error`. The reference below shows
> `ErrorResponse` for `422` because that is what a client will parse.

A resource that exists but belongs to somebody else answers `404`, not `403`.
`403` would confirm the record exists, which is the thing worth withholding.

## Authentication flow

Bearer tokens, `HS256`, sent as `Authorization: Bearer <access_token>`.

| Token | Lifetime | Purpose |
| --- | --- | --- |
| Access | 30 minutes | Every authenticated request. |
| Refresh | 30 days | Obtaining a new pair. |

```
POST /api/v1/auth/register     → account + access + refresh, usable immediately
POST /api/v1/auth/login        → access + refresh, login alert if the device is new
POST /api/v1/auth/refresh      → a new pair; the old refresh token is spent
POST /api/v1/auth/logout       → revokes the presented token
GET  /api/v1/auth/me           → the signed-in account
```

`login` accepts a username in the `email` field. An unknown account and a wrong
password fail identically — distinguishing them turns the endpoint into a
directory of who has registered.

Resetting or changing a password ends every session: whoever prompted the reset
may be holding a live refresh token, and ending them all is the point of
resetting rather than merely changing. `sessions_revoked` reports how many.

Remembered devices are **not** cleared by a password change. `DeviceService`
exposes a `forget` operation for it, but nothing calls it, so the next sign-in
from an already-known device after a password change does not raise an alert.

## Registration and sign-in

Registering creates the account, signs it in **and** mails a six-digit code to
the address given:

```
   Landing page
        │
        ▼
     Sign up            POST /api/v1/auth/register
        │               → 201, account created, access + refresh returned
        │                 a 6-digit code is mailed to the address given
        ▼
   Enter the code       POST /api/v1/auth/verify-email/confirm
        │               → 200, is_verified becomes true, welcome email queued
        │                 (resend with POST /api/v1/auth/verify-email/resend)
        ▼
    Dashboard           GET /api/v1/dashboard   (Authorization: Bearer …)
```

**Verification is not a gate.** The token pair returned by `/auth/register`
works immediately, and every endpoint accepts it before the code is entered.
Sign-in is not blocked either; the only thing that blocks it is a deactivated or
closed account, which answers `403`. What verification changes is one flag —
`user.is_verified` — which records that the address behind the account is one
its owner can actually read.

A client may therefore put the code screen wherever it likes: immediately after
sign-up, behind a banner, or at the point where it first matters. Nothing is
polled, and nothing has to be cleared before the dashboard loads.

**The code is never in an API response.** Not at registration, not on resend,
not in development. It exists in the message and, hashed, in the database.

| Rule | Value |
| --- | --- |
| Length | 6 digits, drawn from `secrets` |
| Lifetime | 10 minutes |
| Uses | One. Spending it consumes it. |
| Wrong guesses | 5, then the code is burnt and a new one must be requested |
| Resend cooldown | 60 seconds (`429` with `Retry-After`) |
| Resend cap | 6 codes per account per hour (`429`) |
| Storage | SHA-256 digest only — never the code |

```bash
curl -X POST localhost:8000/api/v1/auth/register \
  -H 'Content-Type: application/json' \
  -d '{"email":"you@example.com","username":"you","password":"Str0ng!Passw0rd"}'
```

```json
{
  "success": true,
  "message": "Account created successfully.",
  "data": {
    "access_token": "eyJhbGciOiJIUzI1NiIs...",
    "refresh_token": "eyJhbGciOiJIUzI1NiIs...",
    "token_type": "bearer",
    "expires_in": 1800,
    "refresh_expires_in": 2592000,
    "user": {
      "id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
      "email": "you@example.com",
      "username": "you",
      "full_name": null,
      "is_active": true,
      "is_verified": false,
      "role": "user",
      "is_superuser": false,
      "onboarding_completed": false,
      "last_login": null,
      "created_at": "2026-08-06T18:20:11.482Z",
      "updated_at": "2026-08-06T18:20:11.482Z"
    }
  },
  "meta": { "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11" }
}
```

Then, with the code from the email and the access token from above:

```bash
curl -X POST localhost:8000/api/v1/auth/verify-email/confirm \
  -H 'Authorization: Bearer eyJhbGciOiJIUzI1NiIs...' \
  -H 'Content-Type: application/json' \
  -d '{"code":"048213"}'
```

`is_verified` comes back `true`, and the welcome email is queued. Confirming an
address that is already confirmed answers `409` and sends nothing, which is what
keeps the welcome message to exactly one per account.

**Why the confirm endpoint is authenticated.** Six digits is a million
possibilities — small enough that an unauthenticated endpoint would let anybody
grind through codes for an address they do not own. Requiring the account's own
token means the attempt cap is per account, and the cap is what makes a short
code safe.

### Error responses

| Status | When |
| --- | --- |
| `400` | Wrong, expired, already-spent or burnt code. `meta.error.details.attempts_remaining` says how many guesses are left. |
| `409` | The address is already verified. |
| `422` | The code is not six digits. |
| `429` | Asked for another code inside the cooldown, or more than 6 this hour. |

## Changing an email address

`PATCH /users/me` with a new `email`. It takes effect immediately, and the
address must be unused by another account.

**Changing it resets `is_verified` to `false`**, because the old confirmation
said nothing about the new address. There is no interstitial state: the account
moves to the new address straight away, and the flag records that the new one is
unproven. Request a fresh code with `POST /auth/verify-email/resend` to confirm
it.

## Resetting a password

```
POST /api/v1/auth/forgot-password  → always 200, mails a link if the account exists
POST /api/v1/auth/reset-password   → consumes the token, sets the new password
```

`forgot-password` answers identically whether or not the address is registered.
Reporting "no such account" would make it a way to test which addresses have
signed up. The link lives 30 minutes and is single-use; requesting another
invalidates the first.

---

## The email system

### Architecture

Five pieces, each with one job:

| Component | File | Responsibility |
| --- | --- | --- |
| `EmailService` | `app/services/email_service.py` | One method per message. Renders, records, sends. |
| `EmailRenderer` | `app/services/email_renderer.py` | Template → HTML + plain text. |
| `email_transport` | `app/services/email_transport.py` | What a transport is, and which one this deployment uses. |
| `MailjetClient` | `app/services/mailjet_client.py` | The Mailjet transport, its retries and its refusals. |
| `ResendClient` | `app/services/resend_client.py` | The Resend transport, same contract. |
| `email_dispatcher` | `app/services/email_dispatcher.py` | Queues a send to run after the response. |
| `EmailLogRepository` | `app/repositories/email_repository.py` | Queries over what was attempted. |
| `VerificationService` | `app/services/verification_service.py` | Issues and spends the codes that confirm an address. |

A caller names *what happened* — "a booking was confirmed" — and never a
template, a subject line or a provider.

**Sending never raises.** Every message is a side effect of something the user
has already done: the account exists, the booking is made, the ticket is raised.
Losing that because a mail server was briefly unreachable would be the wrong
trade, so a failure is recorded and swallowed. Callers who need to know can read
the returned `EmailLog`.

### Every message the platform sends

Fourteen types, each with its own template and subject. `EmailType` is recorded
on every attempt so a bounce rate can be attributed to one template rather than
to "email" in general — a rate that is entirely one message is a broken
template, which is a different problem from one spread evenly across all of
them.

| `email_type` | Trigger | Goes to | Optional? |
| --- | --- | --- | --- |
| `verification_otp` | `POST /auth/register`, `POST /auth/verify-email/resend` | the account | no |
| `welcome` | The address is confirmed — once per account | the account | no |
| `password_reset` | `POST /auth/forgot-password` | the account | no |
| `login_alert` | Sign-in from an unrecognised device | the account | no |
| `booking_confirmation` | A viewing is booked | the account | no |
| `booking_cancelled` | A viewing is cancelled | the account | no |
| `booking_status` | A viewing is rescheduled or its status changes | the account | no |
| `contact_owner` | `POST /properties/{id}/contact` | the property owner | no |
| `support_ticket` | A ticket is raised | the account | no |
| `support_ticket_admin` | The same ticket | `SUPPORT_EMAIL` | no |
| `support_reply` | Staff reply on a ticket (never an internal note) | the account | no |
| `weekly_recommendations` | `weekly_digest` campaign | the account | **yes** |
| `come_back` | `come_back` campaign | the account | **yes** |
| `miss_you` | `miss_you` campaign | the account | **yes** |

Only the three optional messages carry an unsubscribe line and are suppressed by
a user's notification preference. A verification code, a password reset and a
login alert are security notices; offering to unsubscribe from one would be
nonsense, and letting a preference suppress one would be worse.

**The support inbox copy is not filed against the customer.** It carries no
`user_id`, because it is somebody else's mail — putting it in the customer's
delivery log would show them a message that was never sent to them.

### Background delivery

Every message is queued with FastAPI's `BackgroundTasks`, so no caller ever
waits on the mail provider. Sending inline would mean a user waits on a third
party's API before their booking is confirmed, and a Mailjet outage would become
a Queryly outage.

That has one consequence which dictates the dispatcher's whole design: **a
background task runs after the request-scoped session is closed.** The session
is committed and disposed as the response goes out, so a task holding the
request's `EmailService` would write its delivery log through a dead connection.
A queued message therefore opens a session of its own, builds its own service on
it, and commits independently.

Nothing in the dispatcher raises. A background task's exception surfaces long
after the response has been sent, where no caller can see it and no handler can
turn it into a status code; the only useful thing to do with one is log it.

Because delivery is queued, a `2xx` means the message was **accepted and
queued**, never that it has landed. `POST /properties/{id}/contact` answers
`202` for exactly this reason. Outcomes are readable at `GET /admin/emails`.

The dispatcher checks itself at import: every `EmailType` must have a sender
registered, and every registered sender must exist on `EmailService`. Both are
start-up failures rather than a message that turns out to be unsendable the
first time somebody triggers it.

**Idempotent dispatch.** A caller may name the record a message is about —
ticket creation names `("ticket_id", …)` for both the customer's copy and
support's — and the dispatcher then asks the delivery log whether that message
has already been raised about that record before sending. The log is the right
place to ask, because every send writes its row *before* the transport is
called, so a duplicate is visible whatever became of the first attempt. Failed
rows count: retrying here would turn a provider outage into a second copy of
every message once it cleared. De-duplication is per record, so somebody with
two problems is still answered about both.

### The Mailjet transport

Mailjet is the transport. **The provider is chosen by what is configured, not by
a mode switch**: a deployment holding `MAILJET_API_KEY` and `MAILJET_SECRET_KEY`
sends through Mailjet, one holding `RESEND_API_KEY` sends through Resend, and
there is deliberately no fallback from one to the other — a message that quietly
went out from whichever sender happened to be reachable arrives from an address
the recipient cannot distinguish from a spoof. `provider` on each delivery-log
row records which one carried it.

Mailjet's own SDK (`mailjet-rest`) is **synchronous** — it is `requests`
underneath — so each call is handed to a worker thread rather than being awaited
on the event loop. Calling it directly would block the worker for a whole HTTPS
round trip to a third party and stall every other request in flight.

**A 200 is not a delivery.** Mailjet's Send API v3.1 answers `200 OK` with a
per-message `Status` inside the body, and a message rejected for a bad address
or an unvalidated sender arrives exactly that way — HTTP success, message
failure. Reading only the status code would record those as sent and leave the
delivery log claiming a message reached somebody it never reached, so the body
is what decides. A per-message rejection is never retried.

**A 4xx is never retried** either. A rejected address, an unvalidated sender or a
malformed payload will be rejected identically however many times it is
presented, and retrying only delays recording the failure. Retried: `408`,
`429`, `500`, `502`, `503`, `504`, timeouts and connection errors — up to
`EMAIL_MAX_ATTEMPTS`, with exponential backoff.

Every message goes out with both an HTML and a plain-text part. A message with
no text part is a strong spam signal, and every screen reader working in text
mode shows the text part.

**The unvalidated sender.** Mailjet only sends from an address validated in the
account. The client recognises that refusal and explains it rather than passing
the provider's bare message through, because it is the state every new account
starts in. Validate the address under *Account settings → Sender addresses*, or
point `MAILJET_FROM_EMAIL` at one that already is.

Recipient addresses are masked in the logs (`mu***@example.com`) so the
application log does not become a mailing list. **No credential — key or secret
— ever reaches a log line, an error message, a delivery-log row or an API
response.**

### Rendering

Jinja2 with autoescaping on and `StrictUndefined`. A property title, a support
reply and a customer's own enquiry all reach a template and any of them may
contain a `<`. `StrictUndefined` means a missing variable raises at render time
rather than quietly producing "Hi ," in somebody's inbox; a template that wants
an optional value has to say so with `| default`.

The plain-text alternative is **derived from the rendered HTML** rather than
maintained as a second template. Two templates for one message drift apart the
first time somebody edits only one of them.

A template that will not render is recorded as a failure on the log row and
swallowed — it is a bug, not a transient condition, and retrying it forever
would not help.

### The delivery log

Every attempt writes a row to `email_logs` **before** the provider is called and
updates it with the outcome. A log that contains only successes cannot answer
the one question it exists for: why did this person not get their email.

| Status | Meaning |
| --- | --- |
| `pending` | Written, not yet resolved. |
| `sent` | The provider accepted it. |
| `failed` | Delivery could not be completed; `error` says why. |
| `skipped` | Deliberately not sent — sending is switched off in this environment. |

`skipped` is kept out of the delivery rate. Counting it as failure would make
turning email off look like an outage.

**The body is never recorded.** `payload` holds only non-sensitive context — the
template name, a booking or ticket identifier. Putting the body in the database
would put every password-reset link and every verification code in it in the
clear, and an administrator listing the log would be reading people's inboxes.

`provider` records which transport carried each attempt (`mailjet` or `resend`),
so a delivery question stays answerable across a change of provider.

```
GET /api/v1/admin/emails             → the log, filterable by type, status, account
GET /api/v1/admin/emails/statistics  → counts by outcome and by kind over N days
```

### Re-engagement campaigns

The only messages Queryly sends that nobody asked for, which makes restraint the
whole design. **Three guards, and a message goes out only if it passes all three:**

1. **Preference** — the account has email updates switched on.
2. **Cooldown** — nothing of the kind has gone out for `REENGAGEMENT_COOLDOWN_DAYS`.
3. **Batch cap** — one run contacts at most `REENGAGEMENT_BATCH_LIMIT` people, so
   a misconfigured scheduler cannot mail the whole user base in a loop.

A fourth condition is not a guard but a courtesy: a digest with nothing in it is
worse than no digest, so an account with no listings to show is skipped.

**Verification is not one of the guards.** The campaigns will mail an
unverified address, which is a deliverability risk worth knowing about —
repeatedly mailing addresses that bounce is how a sending domain earns a
reputation problem. `is_verified` is recorded on every account and the
repository can filter on it, so adding the guard is a one-line change if a
deployment's bounce rate calls for it.

| Campaign | Who | Window |
| --- | --- | --- |
| `come_back` | Idle roughly a day, but not yet a week | `COME_BACK_AFTER_HOURS` … `MISS_YOU_AFTER_DAYS` |
| `miss_you` | Idle a week or more | after `MISS_YOU_AFTER_DAYS` |
| `weekly_digest` | Everyone who wants it, active or not | — |

The come-back window is bounded at **both** ends deliberately. Somebody gone a
fortnight is the miss-you campaign's problem; without the upper bound one
absence would earn two emails.

**"Session end" is modelled as absence, not as an event.** A browser cannot
reliably report a closed tab — `unload` does not fire on mobile, and a message
on every close would be spam. `last_active_at` is stamped as the user works and
a nudge is considered once they have been gone long enough. That is why this is
a scheduled job rather than something the frontend calls.

```
POST /api/v1/admin/emails/campaigns/{campaign}/run   → runs one now, reports what it did
```

`limit` may lower the batch cap for a run but never raise it. The response
reports `considered`, `sent`, and `skipped` broken down by which guard stopped
each account.

### Login alerts and device recognition

An alert is only useful if it is rare. One on every sign-in trains people to
ignore it, which is worse than not sending it at all — so a device is remembered
for 90 days and only an unfamiliar one raises an alert.

**The fingerprint is a digest of the browser, the operating system and the
network** — not the address. A phone moving between cell towers changes address
constantly while remaining the same device, so the address is narrowed to its
`/24` (IPv4) or `/48` (IPv6) first. Browser and OS are recorded to the major
version only: a patch release is not a new device, and including it would alert
on every browser update.

This is a deliberately cheap heuristic and a prompt to look, not an
authentication decision — nothing is granted or refused on the strength of it.
When Redis is unavailable the sign-in is treated as **familiar**: an outage is
not evidence that somebody is signing in from somewhere new, and treating it as
such would email every user every time the cache restarted.

### Security model for tokens

**Only digests are stored.** A password-reset token exists in the clear exactly
once, in the message that carries it; the database holds its SHA-256 digest, so
a database read is not equivalent to reading somebody's inbox.

**Reset links are single-use and short-lived.** Thirty minutes, spent on first
use, and issuing a new one invalidates any outstanding token for that account —
a mailbox holding three reset emails has exactly one that works.

The token never appears in a log line or in the delivery log. It appears in an
API response in exactly one case, deliberately: outside production
`POST /auth/forgot-password` returns it as `reset_token` so the flow can be
completed without reading a mailbox. In production it is `null`.

**Verification codes.** A six-digit code is stored only as a SHA-256 digest, for
the same reason as a reset token but with more urgency: a million possibilities
is small enough that a readable column would be equivalent to reading the user's
inbox. The code exists in plain form in the message, and for the instant it is
compared. It is never logged, never returned by an endpoint and never written to
the delivery log's `payload`.

Because the keyspace is small, length is not what makes a code safe — the caps
are. Five wrong guesses burn the record, six codes an hour is the ceiling per
account, and the confirm endpoint is authenticated so both caps are anchored to
one account rather than to whoever is asking.

**A wrong guess is committed before the rejection is raised.** The attempt
counter has to survive the very request it fails, and a request that ends in a
`400` rolls its session back on the way out — so an increment that was only
flushed would be discarded with it, leaving the cap counting towards five and
never arriving. That is the difference between a cap and a decoration, so the
counter is written durably rather than left to the request's own transaction.

The two limits sit deliberately in different places. The 60-second cooldown
lives in Redis; the hourly cap is counted in the database, so the limit that
actually protects somebody's inbox cannot be cleared by restarting the cache. If
Redis is unavailable the cooldown fails open and the hourly cap still holds.

## Rate limiting

Enabled by default. A limited response carries `429` with a `Retry-After`
header.

Proxy headers (`X-Forwarded-For`) are **not** trusted unless
`RATE_LIMIT_TRUST_PROXY_HEADERS` is on. Trusting them by default lets any caller
claim any address and defeat the limiter entirely; turn it on only behind a
proxy that overwrites the header.

## Pagination

Listing endpoints take `page` (from 1), `page_size` (default 20, max 100),
`sort_by` and `sort_order`, and report totals under `meta.pagination`.

```json
{
  "success": true,
  "message": "Accounts retrieved.",
  "data": [],
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
    "pagination": { "page": 1, "page_size": 20, "total_items": 143, "total_pages": 8 }
  }
}
```

---
## Endpoint reference

Every one of the **138 operations** the application serves, grouped as the API groups them. Generated from the running app's OpenAPI document, so nothing here is aspirational.

3 operation(s) carry two tags and so appear under two groups; the counts below therefore sum to 141.

| Group | Operations |
| --- | --- |
| [System](#system) | 2 |
| [Health](#health) | 4 |
| [Meta](#meta) | 1 |
| [Authentication](#authentication) | 10 |
| [Users](#users) | 11 |
| [Administration](#administration) | 16 |
| [Maps & Places](#maps--places) | 10 |
| [Web Search](#web-search) | 6 |
| [AI Chat](#ai-chat) | 19 |
| [Favourites](#favourites) | 7 |
| [Dashboard](#dashboard) | 1 |
| [Properties](#properties) | 10 |
| [Property Visits](#property-visits) | 5 |
| [Customer Support](#customer-support) | 13 |
| [Company](#company) | 2 |
| [Notifications](#notifications) | 6 |
| [Activity](#activity) | 3 |
| [Uploads](#uploads) | 3 |
| [Image Generation](#image-generation) | 5 |
| [Settings](#settings) | 5 |
| [Operations](#operations) | 6 |

### System

Service entrypoints and platform-level information.

#### `GET /api/v1`

**API root**

Authentication: public

Returns the service identity and the entrypoints available on this API version.

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`ServiceInfo`](#schema-serviceinfo) | Successful Response |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "app_name": "string",
    "version": "string",
    "environment": "string",
    "description": "Is this still available?",
    "docs_url": "string",
    "health_url": "string"
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `GET /`

**Service root**

Authentication: public

Returns service identity, environment and documentation entrypoints.

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`ServiceInfo`](#schema-serviceinfo) | Successful Response |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "app_name": "string",
    "version": "string",
    "environment": "string",
    "description": "Is this still available?",
    "docs_url": "string",
    "health_url": "string"
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

### Health

Liveness and readiness probes for the API, database and cache.

#### `GET /api/v1/health`

**Aggregate health check**

Authentication: public

Reports the health of the application, the PostgreSQL database and the Redis cache. Returns `503` when every probed component fails.

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`HealthCheck`](#schema-healthcheck) | Successful Response |
| `503` | [`ErrorResponse`](#schema-errorresponse) | Service Unavailable |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "status": "healthy",
    "app_name": "string",
    "version": "string",
    "environment": "string",
    "uptime_seconds": 1.0,
    "timestamp": "2026-08-06T18:20:11.482Z",
    "components": [
      {
        "name": "Ayesha Khan",
        "status": "healthy",
        "latency_ms": 1.0,
        "details": {}
      }
    ]
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `GET /api/v1/health/live`

**Liveness probe**

Authentication: public

Cheap probe answering as long as the process can serve requests.

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`LivenessCheck`](#schema-livenesscheck) | Successful Response |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "status": "healthy",
    "timestamp": "2026-08-06T18:20:11.482Z"
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `GET /api/v1/health/ready`

**Readiness probe**

Authentication: public

Verifies that every downstream dependency is reachable. Returns `503` while any component is unhealthy so traffic is withheld.

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`HealthCheck`](#schema-healthcheck) | Successful Response |
| `503` | [`ErrorResponse`](#schema-errorresponse) | Service Unavailable |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "status": "healthy",
    "app_name": "string",
    "version": "string",
    "environment": "string",
    "uptime_seconds": 1.0,
    "timestamp": "2026-08-06T18:20:11.482Z",
    "components": [
      {
        "name": "Ayesha Khan",
        "status": "healthy",
        "latency_ms": 1.0,
        "details": {}
      }
    ]
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `GET /api/v1/health/dependencies`

**Dependency status**

Authentication: public

Probes everything the platform depends on and reports each one's configuration, health and latency.

Dependencies are split by what their absence costs. **Required** — PostgreSQL and Redis — are the ones without which the service cannot answer. **Optional** — Groq, Tavily, Nominatim and Overpass — degrade a feature rather than the service: a deployment with no search key still serves accounts and history, and one that cannot reach Overpass still answers questions, just without places.

A provider this deployment has not configured is reported as `configured: false` and is **not** probed — nobody needs a failing check for a feature they deliberately turned off. Nothing here returns credentials, and the endpoint always answers `200` so the report stays readable while things are broken.

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`DependencyReport`](#schema-dependencyreport) | Successful Response |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "status": "healthy",
    "checked_at": "2026-08-06T18:20:11.482Z",
    "required": [
      {
        "name": "Ayesha Khan",
        "kind": "string",
        "configured": true,
        "healthy": true,
        "latency_ms": 1.0,
        "endpoint": "string",
        "details": {}
      }
    ],
    "optional": [
      {
        "name": "Ayesha Khan",
        "kind": "string",
        "configured": true,
        "healthy": true,
        "latency_ms": 1.0,
        "endpoint": "string",
        "details": {}
      }
    ]
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

### Meta

Build, version and runtime metadata.

#### `GET /api/v1/version`

**Version information**

Authentication: public

Returns the application version, the served API version and runtime metadata.

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`VersionInfo`](#schema-versioninfo) | Successful Response |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "app_name": "string",
    "version": "string",
    "api_version": "string",
    "environment": "string",
    "python_version": "string"
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

### Authentication

Registration, sign-in, token lifecycle and password management. Protected endpoints expect an `Authorization: Bearer <access token>` header.

#### `POST /api/v1/auth/register`

**Register an account**

Authentication: public

Creates an account, signs the new user in and mails a six-digit verification code to the address given.

The email address and username must both be unused, and the password must be at least 8 characters long and contain an uppercase letter, a lowercase letter, a number and a special character.

**The account is usable immediately.** Verification records that the address is real; it is not a gate on signing in, and the returned token pair works before the code is entered. `user.is_verified` is `false` until it is.

The code is **never** in this response. It expires after 10 minutes, and is confirmed at `/auth/verify-email/confirm`.

**Request body** (`application/json`, `RegisterRequest`)

| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `email` | string (email) | yes | Email address, stored lower-cased. max length `320` |
| `username` | string | yes | Unique handle: letters, digits, dot, dash and underscore. min length `3`, max length `50` |
| `password` | string (password) | yes | Plaintext password; hashed before storage. min length `8`, max length `128` |
| `full_name` | string \| null | no | Optional display name. |

**Example request**

```json
{
  "email": "you@example.com",
  "username": "you",
  "password": "Str0ng!Passw0rd",
  "full_name": "Ayesha Khan"
}
```

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `201` | [`AuthenticatedResponse`](#schema-authenticatedresponse) | Successful Response |
| `409` | [`ErrorResponse`](#schema-errorresponse) | Conflict |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Unprocessable Content |

**Example response** (`201`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "access_token": "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9...",
    "refresh_token": "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9...",
    "token_type": "bearer",
    "expires_in": 1800,
    "refresh_expires_in": 2592000,
    "user": {
      "id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
      "email": "you@example.com",
      "username": "you",
      "full_name": "Ayesha Khan",
      "is_active": true,
      "is_verified": false,
      "role": "user",
      "is_superuser": true,
      "onboarding_completed": true,
      "last_login": "2026-08-06T18:20:11.482Z",
      "created_at": "2026-08-06T18:20:11.482Z",
      "updated_at": "2026-08-06T18:20:11.482Z"
    }
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `POST /api/v1/auth/verify-email/confirm`

**Confirm an email address with a code**

Authentication: bearer token

Completes verification using the six-digit code mailed at registration.

The code expires after 10 minutes and is spent on first use — presenting it twice fails. Five wrong guesses burn it, and the remaining allowance is reported as `attempts_remaining` in the error details so a client can warn before the last one.

This endpoint is **authenticated**: six digits is short enough to be guessable, so a code is only ever accepted from the account it was issued to.

On success the account is marked verified and the welcome email is queued. An address that is already confirmed answers `409` and sends nothing, so the welcome message goes out exactly once.

**Request body** (`application/json`, `OtpVerifyRequest`)

| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `code` | string | yes | The 6-digit code from the email. Spaces and dashes are stripped, so a pasted `048 213` is accepted. min length `6`, max length `12` |

**Example request**

```json
{
  "code": "048213"
}
```

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`CurrentUserResponse`](#schema-currentuserresponse) | Successful Response |
| `400` | [`ErrorResponse`](#schema-errorresponse) | Wrong, expired, spent or burnt code |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `409` | [`ErrorResponse`](#schema-errorresponse) | Already verified |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Not six digits |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Email address confirmed.",
  "data": {
    "id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
    "email": "you@example.com",
    "username": "you",
    "full_name": "Ayesha Khan",
    "is_active": true,
    "is_verified": true,
    "role": "user",
    "is_superuser": false,
    "onboarding_completed": false,
    "last_login": "2026-08-06T18:20:11.482Z",
    "created_at": "2026-08-06T18:20:11.482Z",
    "updated_at": "2026-08-06T18:20:11.482Z"
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

**Example response** (`400`)

```json
{
  "success": false,
  "message": "That code is not correct. 4 attempt(s) remaining.",
  "data": null,
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
    "error": {
      "code": "bad_request",
      "message": "That code is not correct. 4 attempt(s) remaining.",
      "details": { "attempts_remaining": 4 }
    }
  }
}
```

#### `POST /api/v1/auth/verify-email/resend`

**Resend the verification code**

Authentication: bearer token

Issues a fresh verification code and invalidates any code already outstanding, so a mailbox holding three codes has exactly one that works.

Two limits apply, and they are deliberately kept in different places. A **60-second cooldown** between requests lives in Redis. An **hourly cap** of 6 codes is counted in the database, so it survives a cache flush — the limit that actually protects somebody's inbox must not be clearable by restarting Redis. Either returns `429`, the cooldown with a `Retry-After` header.

An address that is already confirmed answers `409`.

The response reports the masked address and the code's lifetime. It **never** carries the code itself, in any environment.

No request body.

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`OtpIssued`](#schema-otpissued) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `409` | [`ErrorResponse`](#schema-errorresponse) | Already verified |
| `429` | [`ErrorResponse`](#schema-errorresponse) | Too Many Requests |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "A verification code has been sent.",
  "data": {
    "email": "yo***@example.com",
    "purpose": "email_verification",
    "expires_in": 600,
    "resend_after": 60,
    "delivery_pending": true
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `POST /api/v1/auth/login`

**Sign in**

Authentication: public

Verifies credentials and returns an access/refresh pair.

The `email` field also accepts a username. Failures are reported identically whether the account is unknown or the password is wrong.

**Request body** (`application/json`, `LoginRequest`)

| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `email` | string | yes | Email address (or username) identifying the account. min length `3`, max length `320` |
| `password` | string (password) | yes | Clear-text password. min length `1`, max length `1024` |

**Example request**

```json
{
  "email": "you@example.com",
  "password": "Str0ng!Passw0rd"
}
```

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`AuthenticatedResponse`](#schema-authenticatedresponse) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `403` | [`ErrorResponse`](#schema-errorresponse) | Forbidden |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Validation Error |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "access_token": "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9...",
    "refresh_token": "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9...",
    "token_type": "bearer",
    "expires_in": 1800,
    "refresh_expires_in": 2592000,
    "user": {
      "id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
      "email": "you@example.com",
      "username": "you",
      "full_name": "Ayesha Khan",
      "is_active": true,
      "role": "user",
      "is_superuser": true,
      "onboarding_completed": true,
      "last_login": "2026-08-06T18:20:11.482Z",
      "created_at": "2026-08-06T18:20:11.482Z",
      "updated_at": "2026-08-06T18:20:11.482Z"
    }
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `POST /api/v1/auth/refresh`

**Refresh the token pair**

Authentication: public

Exchanges a refresh token for a new pair. The presented token is revoked as part of the exchange, so each refresh token works once.

Rotation is settled against the stored session, not the cache, so a replayed token is refused for its whole lifetime and a cache flush cannot resurrect a session that was signed out.

**Request body** (`application/json`, `RefreshTokenRequest`)

| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `refresh_token` | string | yes | A valid refresh token. min length `1` |

**Example request**

```json
{
  "refresh_token": "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9..."
}
```

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`TokenResponse`](#schema-tokenresponse) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `403` | [`ErrorResponse`](#schema-errorresponse) | Forbidden |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Validation Error |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "access_token": "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9...",
    "refresh_token": "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9...",
    "token_type": "bearer",
    "expires_in": 1800,
    "refresh_expires_in": 2592000
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `POST /api/v1/auth/logout`

**Sign out**

Authentication: Bearer token required

Revokes the access token used to authorise the call, and the refresh token when one is supplied. Both stop working immediately.

**Request body** (`application/json`, `LogoutRequest`)

| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `refresh_token` | string \| null | no | Refresh token to revoke alongside the access token. |

**Example request**

```json
{
  "refresh_token": "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9..."
}
```

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`OperationResult`](#schema-operationresult) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Validation Error |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "detail": "string"
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `POST /api/v1/auth/forgot-password`

**Request a password reset**

Authentication: public

Issues a single-use reset token for a registered address and mails the link that carries it.

The response is identical whether or not the address exists, so this endpoint cannot be used to discover accounts — which is also why it cannot tell you whether anything was sent.

The message is delivered on a background task, so a response means the reset was issued and queued rather than that it has landed. Outside production the token is also returned as `reset_token`, so the flow can be completed without reading a mailbox; it is `null` in production.

**Request body** (`application/json`, `ForgotPasswordRequest`)

| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `email` | string (email) | yes | Email address, stored lower-cased. max length `320` |

**Example request**

```json
{
  "email": "you@example.com"
}
```

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`PasswordResetIssued`](#schema-passwordresetissued) | Successful Response |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Validation Error |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "email_sent": true,
    "expires_in": 1800,
    "reset_token": "3f9a1c7e5b2d48a6"
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `POST /api/v1/auth/reset-password`

**Reset a password**

Authentication: public

Completes a password reset using the token from `/forgot-password`.

The token is single-use and expires after 30 minutes; issuing a new one invalidates any outstanding token for the same account, so a mailbox holding several reset emails has exactly one that works.

**Every session is ended.** Whoever prompted the reset may be holding a live refresh token, and ending them all is the point of resetting rather than merely changing. `sessions_revoked` reports how many.

**Request body** (`application/json`, `ResetPasswordRequest`)

| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `token` | string | yes | Reset token issued by `forgot-password`. min length `1` |
| `new_password` | string (password) | yes | Plaintext password; hashed before storage. min length `8`, max length `128` |

**Example request**

```json
{
  "token": "3f9a1c7e5b2d48a6",
  "new_password": "Str0ng!Passw0rd"
}
```

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`PasswordChangeResult`](#schema-passwordchangeresult) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `403` | [`ErrorResponse`](#schema-errorresponse) | Forbidden |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Validation Error |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "detail": "string",
    "sessions_revoked": 1
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `POST /api/v1/auth/change-password`

**Change the current password**

Authentication: Bearer token required

Replaces the password of the signed-in account after verifying the current one.

**Every other session is ended.** If the password was changed because it was compromised, leaving the attacker's refresh token working would defeat the point. The caller's own access token keeps working until it expires; their refresh token does not, so the client should sign in again or keep the pair it already holds.

**Request body** (`application/json`, `ChangePasswordRequest`)

| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `current_password` | string (password) | yes | The password currently in use. min length `1`, max length `1024` |
| `new_password` | string (password) | yes | Plaintext password; hashed before storage. min length `8`, max length `128` |

**Example request**

```json
{
  "current_password": "Str0ng!Passw0rd",
  "new_password": "Str0ng!Passw0rd"
}
```

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`PasswordChangeResult`](#schema-passwordchangeresult) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `403` | [`ErrorResponse`](#schema-errorresponse) | Forbidden |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Validation Error |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "detail": "string",
    "sessions_revoked": 1
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `GET /api/v1/auth/sessions`

**List my sessions**

Authentication: Bearer token required

Returns the signed-in user's live sessions, newest first — one per refresh token that has not been rotated, revoked or expired.

A session a user does not recognise is a signal their password should be changed, which ends all of them.

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | array of [`SessionResponse`](#schema-sessionresponse) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": [
    {
      "id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
      "user_agent": "string",
      "created_at": "2026-08-06T18:20:11.482Z",
      "expires_at": "2026-08-06T18:20:11.482Z"
    }
  ],
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `POST /api/v1/auth/sessions/revoke-all`

**Sign out everywhere**

Authentication: Bearer token required

Ends every session the signed-in user holds, including the current one. Use this when a device is lost or a session looks unfamiliar.

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`PasswordChangeResult`](#schema-passwordchangeresult) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "detail": "string",
    "sessions_revoked": 1
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `GET /api/v1/auth/me`

**Get the current user**

Authentication: Bearer token required

Returns the account the access token was issued for.

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`CurrentUserResponse`](#schema-currentuserresponse) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
    "email": "you@example.com",
    "username": "you",
    "full_name": "Ayesha Khan",
    "is_active": true,
    "role": "user",
    "is_superuser": true,
    "onboarding_completed": true,
    "last_login": "2026-08-06T18:20:11.482Z",
    "created_at": "2026-08-06T18:20:11.482Z",
    "updated_at": "2026-08-06T18:20:11.482Z"
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

### Users

Profile and account management for the signed-in user, plus the public profile other users may read.

#### `GET /api/v1/users`

**Search accounts (admin)**

Authentication: Bearer token required

Lists accounts with pagination, filtering and sorting. Restricted to superusers.

`q` matches the email address, the handle and the name columns, case-insensitively. Sort with `sort_by` (`created_at`, `updated_at`, `email`, `username`, `last_login`, `deleted_at`) and `sort_order`. Closed accounts are hidden unless `include_deleted=true`.

**Query parameters**

| Name | Type | Required | Notes |
| --- | --- | --- | --- |
| `q` | string \| null | no | Free-text term. |
| `is_active` | boolean \| null | no | Filter by active state. |
| `role` | `user` \| `support_agent` \| `admin` \| null | no | Filter by authorisation role. |
| `include_deleted` | boolean | no | Include closed accounts. default `False` |
| `page` | integer | no | 1-based page number. min `1`, default `1` |
| `page_size` | integer | no | Number of items per page. min `1`, max `100`, default `20` |
| `sort_by` | string \| null | no | Field name to sort by. |
| `sort_order` | `asc` \| `desc` | no | Sort direction. default `asc` |

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | array of [`UserResponse`](#schema-userresponse) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `403` | [`ErrorResponse`](#schema-errorresponse) | Forbidden |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Validation Error |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": [
    {
      "id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
      "created_at": "2026-08-06T18:20:11.482Z",
      "updated_at": "2026-08-06T18:20:11.482Z",
      "email": "you@example.com",
      "username": "you",
      "full_name": "Ayesha Khan",
      "first_name": "Ayesha Khan",
      "last_name": "Ayesha Khan",
      "display_name": "string",
      "bio": "Is this still available?",
      "profile_picture_url": "string",
      "country": "string",
      "city": "Lahore",
      "timezone": "UTC",
      "language": "en",
      "theme": "light",
      "accent_color": "indigo",
      "is_active": true,
      "role": "user",
      "is_superuser": true,
      "onboarding_completed": false,
      "last_login": "2026-08-06T18:20:11.482Z",
      "deleted_at": "2026-08-06T18:20:11.482Z"
    }
  ],
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `GET /api/v1/users/statistics`

**Account statistics (admin)**

Authentication: Bearer token required

Returns how many accounts are active, inactive, verified and closed, plus the total: `{total, active, inactive, verified, deleted}`.

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | object | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `403` | [`ErrorResponse`](#schema-errorresponse) | Forbidden |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {},
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `GET /api/v1/users/me`

**Get my profile**

Authentication: Bearer token required

Returns the full profile of the signed-in account.

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`UserResponse`](#schema-userresponse) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
    "created_at": "2026-08-06T18:20:11.482Z",
    "updated_at": "2026-08-06T18:20:11.482Z",
    "email": "you@example.com",
    "username": "you",
    "full_name": "Ayesha Khan",
    "first_name": "Ayesha Khan",
    "last_name": "Ayesha Khan",
    "display_name": "string",
    "bio": "Is this still available?",
    "profile_picture_url": "string",
    "country": "string",
    "city": "Lahore",
    "timezone": "UTC",
    "language": "en",
    "theme": "light",
    "accent_color": "indigo",
    "is_active": true,
    "role": "user",
    "is_superuser": true,
    "onboarding_completed": false,
    "last_login": "2026-08-06T18:20:11.482Z",
    "deleted_at": "2026-08-06T18:20:11.482Z"
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `PATCH /api/v1/users/me`

**Update my profile**

Authentication: Bearer token required

Applies a partial update to the signed-in account.

Only the fields present in the body are written: omitting a field leaves it untouched, while sending `null` clears it. The handle and the address must both be unused.

**Request body** (`application/json`, `UpdateUserRequest`)

| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `first_name` | string \| null | no | Given name. |
| `last_name` | string \| null | no | Family name. |
| `bio` | string \| null | no | Short self-description. |
| `country` | string \| null | no | ISO 3166-1 alpha-2 country code. |
| `city` | string \| null | no | City of residence. |
| `timezone` | string \| null | no | IANA timezone name. |
| `language` | string \| null | no | Preferred language tag. |
| `username` | string \| null | no | New unique handle. |
| `email` | string (email) \| null | no | New unique email address. |

**Example request**

```json
{
  "bio": "Building Queryly.",
  "city": "Karachi",
  "country": "PK",
  "first_name": "Mubashir",
  "language": "en",
  "last_name": "Gul",
  "timezone": "Asia/Karachi"
}
```

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`UserResponse`](#schema-userresponse) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `403` | [`ErrorResponse`](#schema-errorresponse) | Forbidden |
| `409` | [`ErrorResponse`](#schema-errorresponse) | Conflict |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Unprocessable Content |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
    "created_at": "2026-08-06T18:20:11.482Z",
    "updated_at": "2026-08-06T18:20:11.482Z",
    "email": "you@example.com",
    "username": "you",
    "full_name": "Ayesha Khan",
    "first_name": "Ayesha Khan",
    "last_name": "Ayesha Khan",
    "display_name": "string",
    "bio": "Is this still available?",
    "profile_picture_url": "string",
    "country": "string",
    "city": "Lahore",
    "timezone": "UTC",
    "language": "en",
    "theme": "light",
    "accent_color": "indigo",
    "is_active": true,
    "role": "user",
    "is_superuser": true,
    "onboarding_completed": false,
    "last_login": "2026-08-06T18:20:11.482Z",
    "deleted_at": "2026-08-06T18:20:11.482Z"
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `DELETE /api/v1/users/me`

**Close my account**

Authentication: Bearer token required

Closes the signed-in account.

This is a **soft delete**: the record is kept, `is_active` becomes `false` and `deleted_at` is stamped, so nothing the account owns is lost. The current password and an explicit `confirm: true` are required, and the caller's tokens are revoked immediately.

**Request body** (`application/json`, `DeleteAccountRequest`)

| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `password` | string (password) | yes | The account's current password. min length `8`, max length `128` |
| `confirm` | boolean | no | Must be `true` to acknowledge the account will be closed. default `False` |
| `reason` | string \| null | no | Optional feedback about why the account is closed. |

**Example request**

```json
{
  "confirm": true,
  "password": "Str0ng!Passw0rd"
}
```

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`OperationResult`](#schema-operationresult) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `403` | [`ErrorResponse`](#schema-errorresponse) | Forbidden |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Unprocessable Content |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "detail": "string"
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `GET /api/v1/users/me/account`

**Get my account information**

Authentication: Bearer token required

Returns account status and preferences, without the profile content.

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`AccountInfoResponse`](#schema-accountinforesponse) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
    "email": "you@example.com",
    "username": "you",
    "is_active": true,
    "role": "user",
    "is_superuser": true,
    "is_deleted": true,
    "onboarding_completed": true,
    "timezone": "string",
    "language": "string",
    "theme": "light",
    "accent_color": "string",
    "has_profile_picture": true,
    "last_login": "2026-08-06T18:20:11.482Z",
    "created_at": "2026-08-06T18:20:11.482Z",
    "updated_at": "2026-08-06T18:20:11.482Z",
    "deleted_at": "2026-08-06T18:20:11.482Z"
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `POST /api/v1/users/me/deactivate`

**Deactivate my account**

Authentication: Bearer token required

Suspends the signed-in account without closing it: `is_active` becomes `false` while `deleted_at` stays unset. Sign-in is refused until an administrator reactivates it. The caller's tokens are revoked.

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`OperationResult`](#schema-operationresult) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `403` | [`ErrorResponse`](#schema-errorresponse) | Forbidden |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "detail": "string"
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `POST /api/v1/users/me/profile-picture`

**Upload my profile picture**

Authentication: Bearer token required

Stores a profile picture for the signed-in account.

Accepts JPG, JPEG, PNG and WEBP up to 5 MB. The format is determined from the file's bytes, so renaming a file or spoofing its content type does not get it past validation. Any previous picture is deleted once the new one is stored.

**Request body** (`multipart/form-data`, `Body_upload_my_profile_picture_api_v1_users_me_profile_picture_post`)

| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `file` | string | yes | Image file. Allowed: image/jpeg, image/png, image/webp. |

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `201` | [`ProfileImageResponse`](#schema-profileimageresponse) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `403` | [`ErrorResponse`](#schema-errorresponse) | Forbidden |
| `413` | [`ErrorResponse`](#schema-errorresponse) | Content Too Large |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Unprocessable Content |

**Example response** (`201`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "profile_picture_url": "string",
    "content_type": "string",
    "size_bytes": 1,
    "uploaded_at": "2026-08-06T18:20:11.482Z"
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `DELETE /api/v1/users/me/profile-picture`

**Remove my profile picture**

Authentication: Bearer token required

Detaches and deletes the profile picture of the signed-in account.

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`UserResponse`](#schema-userresponse) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `403` | [`ErrorResponse`](#schema-errorresponse) | Forbidden |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
    "created_at": "2026-08-06T18:20:11.482Z",
    "updated_at": "2026-08-06T18:20:11.482Z",
    "email": "you@example.com",
    "username": "you",
    "full_name": "Ayesha Khan",
    "first_name": "Ayesha Khan",
    "last_name": "Ayesha Khan",
    "display_name": "string",
    "bio": "Is this still available?",
    "profile_picture_url": "string",
    "country": "string",
    "city": "Lahore",
    "timezone": "UTC",
    "language": "en",
    "theme": "light",
    "accent_color": "indigo",
    "is_active": true,
    "role": "user",
    "is_superuser": true,
    "onboarding_completed": false,
    "last_login": "2026-08-06T18:20:11.482Z",
    "deleted_at": "2026-08-06T18:20:11.482Z"
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `GET /api/v1/users/{user_id}`

**Get a public profile**

Authentication: Bearer token required

Returns what another signed-in user may see about an account: handle, display name, bio, picture and coarse location.

The email address, the account flags, the audit timestamps and every internal identifier are withheld. Closed and deactivated accounts report `404`, so the endpoint cannot confirm that an identifier was ever in use.

**Path parameters**

| Name | Type | Required | Notes |
| --- | --- | --- | --- |
| `user_id` | string (uuid) | yes | Account identifier. |

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`PublicUserResponse`](#schema-publicuserresponse) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `404` | [`ErrorResponse`](#schema-errorresponse) | Not Found |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Validation Error |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "username": "you",
    "display_name": "string",
    "bio": "Is this still available?",
    "profile_picture_url": "string",
    "country": "string",
    "city": "Lahore",
    "member_since": "2026-08-06T18:20:11.482Z"
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `POST /api/v1/users/{user_id}/reactivate`

**Reactivate an account (admin)**

Authentication: Bearer token required

Reopens a deactivated or closed account: `is_active` becomes `true` and `deleted_at` is cleared. Restricted to superusers.

**Path parameters**

| Name | Type | Required | Notes |
| --- | --- | --- | --- |
| `user_id` | string (uuid) | yes | — |

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`UserResponse`](#schema-userresponse) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `403` | [`ErrorResponse`](#schema-errorresponse) | Forbidden |
| `404` | [`ErrorResponse`](#schema-errorresponse) | Not Found |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Validation Error |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
    "created_at": "2026-08-06T18:20:11.482Z",
    "updated_at": "2026-08-06T18:20:11.482Z",
    "email": "you@example.com",
    "username": "you",
    "full_name": "Ayesha Khan",
    "first_name": "Ayesha Khan",
    "last_name": "Ayesha Khan",
    "display_name": "string",
    "bio": "Is this still available?",
    "profile_picture_url": "string",
    "country": "string",
    "city": "Lahore",
    "timezone": "UTC",
    "language": "en",
    "theme": "light",
    "accent_color": "indigo",
    "is_active": true,
    "role": "user",
    "is_superuser": true,
    "onboarding_completed": false,
    "last_login": "2026-08-06T18:20:11.482Z",
    "deleted_at": "2026-08-06T18:20:11.482Z"
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

### Administration

Account administration; restricted to superusers.

#### `GET /api/v1/users`

**Search accounts (admin)**

Authentication: Bearer token required

Lists accounts with pagination, filtering and sorting. Restricted to superusers.

`q` matches the email address, the handle and the name columns, case-insensitively. Sort with `sort_by` (`created_at`, `updated_at`, `email`, `username`, `last_login`, `deleted_at`) and `sort_order`. Closed accounts are hidden unless `include_deleted=true`.

**Query parameters**

| Name | Type | Required | Notes |
| --- | --- | --- | --- |
| `q` | string \| null | no | Free-text term. |
| `is_active` | boolean \| null | no | Filter by active state. |
| `role` | `user` \| `support_agent` \| `admin` \| null | no | Filter by authorisation role. |
| `include_deleted` | boolean | no | Include closed accounts. default `False` |
| `page` | integer | no | 1-based page number. min `1`, default `1` |
| `page_size` | integer | no | Number of items per page. min `1`, max `100`, default `20` |
| `sort_by` | string \| null | no | Field name to sort by. |
| `sort_order` | `asc` \| `desc` | no | Sort direction. default `asc` |

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | array of [`UserResponse`](#schema-userresponse) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `403` | [`ErrorResponse`](#schema-errorresponse) | Forbidden |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Validation Error |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": [
    {
      "id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
      "created_at": "2026-08-06T18:20:11.482Z",
      "updated_at": "2026-08-06T18:20:11.482Z",
      "email": "you@example.com",
      "username": "you",
      "full_name": "Ayesha Khan",
      "first_name": "Ayesha Khan",
      "last_name": "Ayesha Khan",
      "display_name": "string",
      "bio": "Is this still available?",
      "profile_picture_url": "string",
      "country": "string",
      "city": "Lahore",
      "timezone": "UTC",
      "language": "en",
      "theme": "light",
      "accent_color": "indigo",
      "is_active": true,
      "role": "user",
      "is_superuser": true,
      "onboarding_completed": false,
      "last_login": "2026-08-06T18:20:11.482Z",
      "deleted_at": "2026-08-06T18:20:11.482Z"
    }
  ],
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `GET /api/v1/users/statistics`

**Account statistics (admin)**

Authentication: Bearer token required

Returns how many accounts are active, inactive, verified and closed, plus the total: `{total, active, inactive, verified, deleted}`.

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | object | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `403` | [`ErrorResponse`](#schema-errorresponse) | Forbidden |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {},
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `POST /api/v1/users/{user_id}/reactivate`

**Reactivate an account (admin)**

Authentication: Bearer token required

Reopens a deactivated or closed account: `is_active` becomes `true` and `deleted_at` is cleared. Restricted to superusers.

**Path parameters**

| Name | Type | Required | Notes |
| --- | --- | --- | --- |
| `user_id` | string (uuid) | yes | — |

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`UserResponse`](#schema-userresponse) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `403` | [`ErrorResponse`](#schema-errorresponse) | Forbidden |
| `404` | [`ErrorResponse`](#schema-errorresponse) | Not Found |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Validation Error |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
    "created_at": "2026-08-06T18:20:11.482Z",
    "updated_at": "2026-08-06T18:20:11.482Z",
    "email": "you@example.com",
    "username": "you",
    "full_name": "Ayesha Khan",
    "first_name": "Ayesha Khan",
    "last_name": "Ayesha Khan",
    "display_name": "string",
    "bio": "Is this still available?",
    "profile_picture_url": "string",
    "country": "string",
    "city": "Lahore",
    "timezone": "UTC",
    "language": "en",
    "theme": "light",
    "accent_color": "indigo",
    "is_active": true,
    "role": "user",
    "is_superuser": true,
    "onboarding_completed": false,
    "last_login": "2026-08-06T18:20:11.482Z",
    "deleted_at": "2026-08-06T18:20:11.482Z"
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `GET /api/v1/admin/users`

**List accounts**

Authentication: Bearer token required

Returns every account, newest first, with pagination metadata in `meta.pagination`.

`q` matches email address, username and name. The `is_active` and `is_active` filters on status, `role` narrows to one authorisation role, and `include_deleted` brings closed accounts back into the listing — they are hidden by default because a closed account is not one an operator is usually looking for.

**Query parameters**

| Name | Type | Required | Notes |
| --- | --- | --- | --- |
| `q` | string \| null | no | Free-text search. |
| `is_active` | boolean \| null | no | Filter on the active flag. |
| `role` | `user` \| `support_agent` \| `admin` \| null | no | Filter on authorisation role. |
| `include_deleted` | boolean | no | Include closed accounts. default `False` |
| `page` | integer | no | 1-based page number. min `1`, default `1` |
| `page_size` | integer | no | Number of items per page. min `1`, max `100`, default `20` |
| `sort_by` | string \| null | no | Field name to sort by. |
| `sort_order` | `asc` \| `desc` | no | Sort direction. default `asc` |

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | array of [`UserResponse`](#schema-userresponse) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `403` | [`ErrorResponse`](#schema-errorresponse) | Forbidden |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Validation Error |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": [
    {
      "id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
      "created_at": "2026-08-06T18:20:11.482Z",
      "updated_at": "2026-08-06T18:20:11.482Z",
      "email": "you@example.com",
      "username": "you",
      "full_name": "Ayesha Khan",
      "first_name": "Ayesha Khan",
      "last_name": "Ayesha Khan",
      "display_name": "string",
      "bio": "Is this still available?",
      "profile_picture_url": "string",
      "country": "string",
      "city": "Lahore",
      "timezone": "UTC",
      "language": "en",
      "theme": "light",
      "accent_color": "indigo",
      "is_active": true,
      "role": "user",
      "is_superuser": true,
      "onboarding_completed": false,
      "last_login": "2026-08-06T18:20:11.482Z",
      "deleted_at": "2026-08-06T18:20:11.482Z"
    }
  ],
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `GET /api/v1/admin/users/statistics`

**Account statistics**

Authentication: Bearer token required

Returns how many accounts exist, split by active, verified, closed and privileged.

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`UserStatistics`](#schema-userstatistics) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `403` | [`ErrorResponse`](#schema-errorresponse) | Forbidden |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "total": 1,
    "active": 1,
    "inactive": 1,
    "verified": 1,
    "deleted": 1,
    "superusers": 1
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `GET /api/v1/admin/users/{user_id}`

**Inspect an account**

Authentication: Bearer token required

Returns one account — including a closed one — together with how much it owns: conversations, messages, searches, bookmarks and the model tokens billed to it.

**Path parameters**

| Name | Type | Required | Notes |
| --- | --- | --- | --- |
| `user_id` | string (uuid) | yes | Account identifier. |

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`AdminUserDetail`](#schema-adminuserdetail) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `403` | [`ErrorResponse`](#schema-errorresponse) | Forbidden |
| `404` | [`ErrorResponse`](#schema-errorresponse) | Not Found |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Validation Error |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
    "email": "you@example.com",
    "username": "you",
    "display_name": "string",
    "is_active": true,
    "role": "user",
    "is_superuser": true,
    "is_deleted": true,
    "last_login": "2026-08-06T18:20:11.482Z",
    "created_at": "2026-08-06T18:20:11.482Z",
    "deleted_at": "2026-08-06T18:20:11.482Z",
    "conversations": 1,
    "messages": 1,
    "searches": 1,
    "favorites": 1,
    "total_tokens": 1
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `DELETE /api/v1/admin/users/{user_id}`

**Close an account**

Authentication: Bearer token required

Closes an account: `is_active` becomes false and `deleted_at` is stamped. **Nothing is removed** — the conversations, searches and bookmarks are the user's data, and a mistaken click must be undoable with `POST /admin/users/{user_id}/enable`.

Refused for the acting administrator's own account, and for the last remaining administrator.

**Path parameters**

| Name | Type | Required | Notes |
| --- | --- | --- | --- |
| `user_id` | string (uuid) | yes | Account identifier. |

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`AdminActionResult`](#schema-adminactionresult) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `403` | [`ErrorResponse`](#schema-errorresponse) | Forbidden |
| `404` | [`ErrorResponse`](#schema-errorresponse) | Not Found |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Validation Error |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "user": {
      "id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
      "email": "you@example.com",
      "username": "you",
      "display_name": "string",
      "is_active": true,
      "role": "user",
      "is_superuser": true,
      "is_deleted": true,
      "last_login": "2026-08-06T18:20:11.482Z",
      "created_at": "2026-08-06T18:20:11.482Z",
      "deleted_at": "2026-08-06T18:20:11.482Z",
      "conversations": 1,
      "messages": 1,
      "searches": 1,
      "favorites": 1,
      "total_tokens": 1
    },
    "action": "string"
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `POST /api/v1/admin/users/{user_id}/enable`

**Enable an account**

Authentication: Bearer token required

Re-enables a suspended account, and reopens a closed one. Everything the account owns is still there: closing never removed it.

**Path parameters**

| Name | Type | Required | Notes |
| --- | --- | --- | --- |
| `user_id` | string (uuid) | yes | Account identifier. |

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`AdminActionResult`](#schema-adminactionresult) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `403` | [`ErrorResponse`](#schema-errorresponse) | Forbidden |
| `404` | [`ErrorResponse`](#schema-errorresponse) | Not Found |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Validation Error |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "user": {
      "id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
      "email": "you@example.com",
      "username": "you",
      "display_name": "string",
      "is_active": true,
      "role": "user",
      "is_superuser": true,
      "is_deleted": true,
      "last_login": "2026-08-06T18:20:11.482Z",
      "created_at": "2026-08-06T18:20:11.482Z",
      "deleted_at": "2026-08-06T18:20:11.482Z",
      "conversations": 1,
      "messages": 1,
      "searches": 1,
      "favorites": 1,
      "total_tokens": 1
    },
    "action": "string"
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `POST /api/v1/admin/users/{user_id}/disable`

**Disable an account**

Authentication: Bearer token required

Suspends an account: it can no longer sign in or use a token, but nothing it owns is touched.

An administrator cannot disable their own account — that is the quickest way to lock an operator out of the platform they administer.

**Path parameters**

| Name | Type | Required | Notes |
| --- | --- | --- | --- |
| `user_id` | string (uuid) | yes | Account identifier. |

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`AdminActionResult`](#schema-adminactionresult) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `403` | [`ErrorResponse`](#schema-errorresponse) | Forbidden |
| `404` | [`ErrorResponse`](#schema-errorresponse) | Not Found |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Validation Error |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "user": {
      "id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
      "email": "you@example.com",
      "username": "you",
      "display_name": "string",
      "is_active": true,
      "role": "user",
      "is_superuser": true,
      "is_deleted": true,
      "last_login": "2026-08-06T18:20:11.482Z",
      "created_at": "2026-08-06T18:20:11.482Z",
      "deleted_at": "2026-08-06T18:20:11.482Z",
      "conversations": 1,
      "messages": 1,
      "searches": 1,
      "favorites": 1,
      "total_tokens": 1
    },
    "action": "string"
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `GET /api/v1/admin/statistics`

**Platform statistics**

Authentication: Bearer token required

Returns the size of the platform — accounts, conversations, messages, searches and bookmarks — alongside the request and cache counters for the worker that answered.

The stored totals are platform-wide; the request and cache figures describe one process, so behind several workers they will differ between calls.

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`PlatformStatistics`](#schema-platformstatistics) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `403` | [`ErrorResponse`](#schema-errorresponse) | Forbidden |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "users": {
      "total": 1,
      "active": 1,
      "inactive": 1,
      "verified": 1,
      "deleted": 1,
      "superusers": 1
    },
    "conversations": 1,
    "messages": 1,
    "searches": 1,
    "favorites": 1,
    "requests": 1,
    "cache": {},
    "uptime_seconds": 1.0
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `GET /api/v1/admin/statistics/database`

**Database statistics**

Authentication: Bearer token required

Returns exact row counts per table plus the connection-pool state and probe latency for PostgreSQL. The counts are exact rather than estimated: these tables are small enough for that to be cheap, and an operator comparing two environments wants the real number.

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`DatabaseStatistics`](#schema-databasestatistics) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `403` | [`ErrorResponse`](#schema-errorresponse) | Forbidden |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "healthy": true,
    "latency_ms": 1.0,
    "host": "",
    "pool": {},
    "tables": {},
    "rows": 1
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `GET /api/v1/admin/statistics/cache`

**Cache statistics**

Authentication: Bearer token required

Returns hit and miss counters for this worker together with what each cache namespace currently holds. Entry counts come from a scan and are a snapshot rather than a live figure.

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | object | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `403` | [`ErrorResponse`](#schema-errorresponse) | Forbidden |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {},
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `GET /api/v1/admin/statistics/redis`

**Redis statistics**

Authentication: Bearer token required

Returns Redis health, probe latency, connection-pool usage and how many times this worker has had to rebuild its pool. A rising `reconnects` figure is the first sign of an unstable link.

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | object | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `403` | [`ErrorResponse`](#schema-errorresponse) | Forbidden |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {},
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `GET /api/v1/admin/emails`

**List email delivery attempts (admin)**

Authentication: Bearer token required

Returns the delivery log, newest first, with pagination metadata in `meta.pagination`.

**The message body is not recorded and so is not returned.** An agent debugging a delivery needs to know what was sent and whether it arrived, not to be able to read somebody's password-reset link out of the log. `payload` holds only non-sensitive context such as the template name and a booking identifier.

Filter by `email_type`, by `status`, or by `user_id` to see everything one account has been sent.

**Query parameters**

| Name | Type | Required | Notes |
| --- | --- | --- | --- |
| `user_id` | string (uuid) \| null | no | Restrict to one account. |
| `email_type` | `password_reset` \| `login_alert` \| `booking_confirmation` \| `booking_cancelled` \| `booking_status` \| `contact_owner` \| `support_ticket` \| `support_reply` \| `weekly_recommendations` \| `come_back` \| `miss_you` \| null | no | Restrict to one kind. |
| `status` | `pending` \| `sent` \| `failed` \| `skipped` \| null | no | Restrict to one outcome. |
| `page` | integer | no | 1-based page number. min `1`, default `1` |
| `page_size` | integer | no | Number of items per page. min `1`, max `100`, default `20` |
| `sort_by` | string \| null | no | Field name to sort by. |
| `sort_order` | `asc` \| `desc` | no | Sort direction. default `asc` |

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | array of [`EmailLogResponse`](#schema-emaillogresponse) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `403` | [`ErrorResponse`](#schema-errorresponse) | Forbidden |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Validation Error |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": [
    {
      "id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
      "created_at": "2026-08-06T18:20:11.482Z",
      "updated_at": "2026-08-06T18:20:11.482Z",
      "user_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
      "email_type": "password_reset",
      "recipient": "you@example.com",
      "subject": "3 Bed Apartment in Gulberg",
      "status": "pending",
      "attempts": 1,
      "provider_message_id": "string",
      "error": "string",
      "sent_at": "2026-08-06T18:20:11.482Z"
    }
  ],
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `GET /api/v1/admin/emails/statistics`

**Email delivery statistics (admin)**

Authentication: Bearer token required

Counts delivery attempts by outcome and by kind over the last `days` days, with `delivery_rate` as the share accepted by the transport.

Counting by kind matters: a bounce rate that is entirely one template is a broken template, which is a different problem from a rate spread evenly across all of them, which is a sending-domain problem.

`skipped` counts messages that were never attempted because sending is switched off — that is configuration, not failure, so it is kept out of `failed` and out of the delivery rate.

**Query parameters**

| Name | Type | Required | Notes |
| --- | --- | --- | --- |
| `days` | integer | no | Window in days. min `1`, max `365`, default `30` |

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`EmailStatistics`](#schema-emailstatistics) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `403` | [`ErrorResponse`](#schema-errorresponse) | Forbidden |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Validation Error |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "total": 1,
    "sent": 1,
    "failed": 1,
    "pending": 1,
    "skipped": 1,
    "delivery_rate": 1.0,
    "by_type": {}
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `POST /api/v1/admin/emails/campaigns/{campaign}/run`

**Run a re-engagement campaign (admin)**

Authentication: Bearer token required

Runs one of the three re-engagement campaigns now and reports what it did. Intended to be driven by a scheduler — the same work the `scripts/run_campaigns.py` cron entry point performs — and exposed here so a run can be triggered and inspected without shell access.\n\n**Campaigns:**\n\n- `come_back` — people idle for around a day, but not yet a week. The window is bounded at both ends so one absence does not earn two emails.\n- `miss_you` — people idle for a week or more.\n- `weekly_digest` — everyone who wants it, active or not.\n\n**Four guards apply before anything is sent**, and `skipped` reports which one stopped each account: the account wants email (`opted_out`), its address is confirmed, nothing of the kind has gone out for a fortnight (`cooldown`), and there is something worth showing (`nothing_to_show`) — a digest with nothing in it is worse than no digest.\n\nOne run is capped so a misconfigured scheduler cannot mail the whole user base in a loop. `limit` may lower that cap but never raise it.\n\nSending happens on background tasks, so `sent` counts messages queued, not messages delivered — check `/admin/emails` for outcomes.

**Path parameters**

| Name | Type | Required | Notes |
| --- | --- | --- | --- |
| `campaign` | `come_back` \| `miss_you` \| `weekly_digest` | yes | Which campaign to run. |

**Query parameters**

| Name | Type | Required | Notes |
| --- | --- | --- | --- |
| `limit` | integer \| null | no | Lower the batch cap for this run. |

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`CampaignRunResponse`](#schema-campaignrunresponse) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `403` | [`ErrorResponse`](#schema-errorresponse) | Forbidden |
| `404` | [`ErrorResponse`](#schema-errorresponse) | Not Found |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Validation Error |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "campaign": "string",
    "considered": 1,
    "sent": 1,
    "skipped": {}
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

### Maps & Places

Geocoding, reverse geocoding and nearby place search over OpenStreetMap: Nominatim resolves addresses, Overpass finds businesses around a point. The assistant recognises when a message needs a nearby place and asks for a location only when it has none.

#### `POST /api/v1/location/geocode`

**Resolve an address into coordinates**

Authentication: Bearer token required

Forward geocoding through Nominatim.

Answers are cached twice — in Redis for the short term and in the `location_cache` table for the long term — because the geocoder is a free, shared service with a one-request-per-second policy that this client enforces.

Returns the best match first; raise `limit` to see alternatives.

**Request body** (`application/json`, `GeocodeRequest`)

| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `address` | string | yes | Address or place name to resolve. min length `2`, max length `500` |
| `country_code` | string \| null | no | ISO 3166-1 alpha-2 code to bias the search towards. |
| `limit` | integer | no | Maximum candidates to return. min `1.0`, max `10.0`, default `1` |

**Example request**

```json
{
  "address": "Empress Market, Karachi",
  "limit": 1
}
```

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | array of [`LocationResponse`](#schema-locationresponse) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `404` | [`ErrorResponse`](#schema-errorresponse) | Not Found |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Validation Error |
| `429` | [`ErrorResponse`](#schema-errorresponse) | Too Many Requests |
| `502` | [`ErrorResponse`](#schema-errorresponse) | Bad Gateway |
| `503` | [`ErrorResponse`](#schema-errorresponse) | Service Unavailable |
| `504` | [`ErrorResponse`](#schema-errorresponse) | Gateway Timeout |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": [
    {
      "display_name": "string",
      "latitude": 1.0,
      "longitude": 1.0,
      "address": "Gulberg III, Lahore",
      "city": "Lahore",
      "state": "string",
      "country": "string",
      "country_code": "string",
      "postal_code": "string",
      "place_type": "string",
      "osm_url": "string",
      "provider": "nominatim",
      "cached": false
    }
  ],
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `POST /api/v1/location/reverse-geocode`

**Resolve coordinates into an address**

Authentication: Bearer token required

Reverse geocoding through Nominatim: turns a latitude and longitude into a street address, city and country.

Coordinates are rounded before they become a cache key, so callers a few metres apart share one answer.

**Request body** (`application/json`, `ReverseGeocodeRequest`)

| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `latitude` | number | yes | Latitude in decimal degrees. min `-90.0`, max `90.0` |
| `longitude` | number | yes | Longitude in decimal degrees. min `-180.0`, max `180.0` |

**Example request**

```json
{
  "latitude": 24.8607,
  "longitude": 67.0011
}
```

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`LocationResponse`](#schema-locationresponse) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `404` | [`ErrorResponse`](#schema-errorresponse) | Not Found |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Validation Error |
| `429` | [`ErrorResponse`](#schema-errorresponse) | Too Many Requests |
| `502` | [`ErrorResponse`](#schema-errorresponse) | Bad Gateway |
| `503` | [`ErrorResponse`](#schema-errorresponse) | Service Unavailable |
| `504` | [`ErrorResponse`](#schema-errorresponse) | Gateway Timeout |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "display_name": "string",
    "latitude": 1.0,
    "longitude": 1.0,
    "address": "Gulberg III, Lahore",
    "city": "Lahore",
    "state": "string",
    "country": "string",
    "country_code": "string",
    "postal_code": "string",
    "place_type": "string",
    "osm_url": "string",
    "provider": "nominatim",
    "cached": false
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `POST /api/v1/location/search`

**Search for a place by name**

Authentication: Bearer token required

Free-text place search: `Karachi airport`, `Empress Market`, `Heathrow`.

Pass coordinates to bias results towards a point — useful when a name is ambiguous across countries. This searches the *map*, not the businesses around you; for that use `/location/nearby`.

**Request body** (`application/json`, `PlaceSearchRequest`)

| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `query` | string | yes | What to look for. min length `2`, max length `500` |
| `latitude` | number \| null | no | Bias results near this point. |
| `longitude` | number \| null | no | Bias results near this point. |
| `country_code` | string \| null | no | Restrict to a country. |
| `limit` | integer | no | Maximum results to return. min `1.0`, max `20.0`, default `5` |

**Example request**

```json
{
  "latitude": 24.8607,
  "longitude": 67.0011,
  "query": "Karachi airport"
}
```

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | array of [`LocationResponse`](#schema-locationresponse) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Validation Error |
| `429` | [`ErrorResponse`](#schema-errorresponse) | Too Many Requests |
| `502` | [`ErrorResponse`](#schema-errorresponse) | Bad Gateway |
| `503` | [`ErrorResponse`](#schema-errorresponse) | Service Unavailable |
| `504` | [`ErrorResponse`](#schema-errorresponse) | Gateway Timeout |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": [
    {
      "display_name": "string",
      "latitude": 1.0,
      "longitude": 1.0,
      "address": "Gulberg III, Lahore",
      "city": "Lahore",
      "state": "string",
      "country": "string",
      "country_code": "string",
      "postal_code": "string",
      "place_type": "string",
      "osm_url": "string",
      "provider": "nominatim",
      "cached": false
    }
  ],
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `POST /api/v1/location/nearby`

**Find businesses near a point**

Authentication: Bearer token required

Searches OpenStreetMap through Overpass for places of a category around a point.

**Where to search.** Supply `latitude`/`longitude`, or an `address` to geocode first, or neither — in which case the location last recorded for the signed-in user is used. With none of the three available the request fails with `location_required` rather than guessing.

**What to search for.** Give a `category`, or a `keyword` a category can be inferred from: `keyword="plumbing"` finds plumbers.

**Ordering.** The default blends proximity, how completely each entry is described, and how established the place appears; `sort_by` can ask for plain distance, rating or name instead. `open_now` drops places whose opening hours say they are closed, while keeping those that do not say — OpenStreetMap coverage of hours is patchy.

Coordinates sent here are remembered as the user's location unless `save_location` is `false`.

**Request body** (`application/json`, `NearbySearchRequest`)

| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `category` | `plumber` \| `electrician` \| `mechanic` \| `barber` \| `salon` \| `restaurant` \| `cafe` \| `coffee_shop` \| `hotel` \| `airbnb` \| `hospital` \| `clinic` \| `pharmacy` \| `bank` \| `atm` \| `mosque` \| `church` \| `school` \| `university` \| `shopping_mall` \| `supermarket` \| `property_agency` \| `rental_home` \| `apartment` \| `gym` \| `coworking_space` \| `petrol_station` \| `taxi_service` \| `bus_stop` \| `train_station` \| `airport` \| `police_station` \| `government_office` \| `post_office` \| null | no | Kind of place to look for. |
| `keyword` | string \| null | no | Free text to match against names, and to infer a category from. |
| `latitude` | number \| null | no | Centre of the search. |
| `longitude` | number \| null | no | Centre of the search. |
| `address` | string \| null | no | Address to geocode and search around. |
| `radius_meters` | integer | no | How far from the centre to search. min `50.0`, max `50000.0`, default `3000` |
| `limit` | integer | no | Maximum places to return. min `1.0`, max `100.0`, default `20` |
| `open_now` | boolean | no | Keep only places whose opening hours say they are open. default `False` |
| `sort_by` | `relevance` \| `distance` \| `rating` \| `name` | no | How to order the results. default `relevance` |
| `save_location` | boolean | no | Remember these coordinates as the user's location for later requests. default `True` |

**Example request**

```json
{
  "category": "plumber",
  "keyword": "string",
  "latitude": 1.0,
  "longitude": 1.0,
  "address": "Gulberg III, Lahore",
  "radius_meters": 3000,
  "limit": 20,
  "open_now": false,
  "sort_by": "relevance",
  "save_location": true
}
```

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`NearbyResponse`](#schema-nearbyresponse) | Successful Response |
| `400` | [`ErrorResponse`](#schema-errorresponse) | Bad Request |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `404` | [`ErrorResponse`](#schema-errorresponse) | Not Found |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Validation Error |
| `429` | [`ErrorResponse`](#schema-errorresponse) | Too Many Requests |
| `502` | [`ErrorResponse`](#schema-errorresponse) | Bad Gateway |
| `503` | [`ErrorResponse`](#schema-errorresponse) | Service Unavailable |
| `504` | [`ErrorResponse`](#schema-errorresponse) | Gateway Timeout |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "category": "plumber",
    "center": {
      "latitude": 1.0,
      "longitude": 1.0
    },
    "radius_meters": 1,
    "location": "Gulberg III, Lahore",
    "results": [
      {
        "name": "Ayesha Khan",
        "category": "plumber",
        "osm_type": "string",
        "osm_id": 1,
        "latitude": 1.0,
        "longitude": 1.0,
        "address": "Gulberg III, Lahore",
        "city": "Lahore",
        "distance_meters": 1.0,
        "osm_url": "string",
        "phone": "+92 300 1234567",
        "website": "string",
        "opening_hours": {
          "raw": "string",
          "open_now": true
        },
        "rating": 1.0,
        "completeness": 0.0,
        "popularity": 0.0,
        "rank_score": 0.0,
        "tags": {}
      }
    ],
    "total": 1,
    "provider": "overpass",
    "cached": false,
    "duration_ms": 1.0
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `GET /api/v1/location/me`

**Get my stored location**

Authentication: Bearer token required

Returns the coordinates the backend currently holds for the signed-in user, alongside the city and country from their profile. This is what the assistant consults before asking where you are.

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`UserLocation`](#schema-userlocation) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "latitude": 1.0,
    "longitude": 1.0,
    "updated_at": "2026-08-06T18:20:11.482Z",
    "city": "Lahore",
    "country": "string"
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `DELETE /api/v1/location/me`

**Forget my stored location**

Authentication: Bearer token required

Clears the coordinates held for the signed-in user. The profile is untouched.

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`UserLocation`](#schema-userlocation) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "latitude": 1.0,
    "longitude": 1.0,
    "updated_at": "2026-08-06T18:20:11.482Z",
    "city": "Lahore",
    "country": "string"
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `GET /api/v1/location/history`

**List my location searches**

Authentication: Bearer token required

Returns the nearby searches the signed-in user has run — what was looked for, where, within what radius, how long it took and how many places came back — newest first.

This list is separate from the web-search history at `/search/history`. Pass `q` to match the query text, `provider` to keep one upstream's entries, `cached` to separate the searches that avoided a call, and `since`/`until` to bound the period.

**Query parameters**

| Name | Type | Required | Notes |
| --- | --- | --- | --- |
| `q` | string \| null | no | Free-text query search. |
| `provider` | string \| null | no | Keep only this provider's entries. |
| `cached` | boolean \| null | no | Keep only cached, or only uncached, entries. |
| `since` | string (date-time) \| null | no | Keep only entries at or after this instant (UTC). |
| `until` | string (date-time) \| null | no | Keep only entries at or before this instant (UTC). |
| `page` | integer | no | 1-based page number. min `1`, default `1` |
| `page_size` | integer | no | Number of items per page. min `1`, max `100`, default `20` |
| `sort_by` | string \| null | no | Field name to sort by. |
| `sort_order` | `asc` \| `desc` | no | Sort direction. default `asc` |

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | array of [`LocationHistoryResponse`](#schema-locationhistoryresponse) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Validation Error |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": [
    {
      "id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
      "created_at": "2026-08-06T18:20:11.482Z",
      "updated_at": "2026-08-06T18:20:11.482Z",
      "user_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
      "conversation_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
      "query": "3 bed apartment in Lahore",
      "search_type": "string",
      "latitude": 1.0,
      "longitude": 1.0,
      "radius_meters": 1,
      "provider": "string",
      "result_count": 1,
      "duration_ms": 1,
      "cached": true
    }
  ],
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `DELETE /api/v1/location/history`

**Clear my location history**

Authentication: Bearer token required

Deletes every nearby search the signed-in user has recorded. The web-search history and the conversations those searches informed are left untouched.

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`LocationDeletionResult`](#schema-locationdeletionresult) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "deleted": 1
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `GET /api/v1/location/history/statistics`

**My location statistics**

Authentication: Bearer token required

Returns how many nearby searches were run, how many were cached, and the most frequent ones.

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`LocationHistoryStats`](#schema-locationhistorystats) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "total": 1,
    "cached": 1,
    "by_category": {},
    "top_queries": [
      "string"
    ]
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `DELETE /api/v1/location/history/{entry_id}`

**Delete one location search**

Authentication: Bearer token required

Removes a single entry from the signed-in user's location history. An entry belonging to someone else — or a web search, which lives under `/search/history` — answers `404`.

**Path parameters**

| Name | Type | Required | Notes |
| --- | --- | --- | --- |
| `entry_id` | string (uuid) | yes | History entry identifier. |

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | null | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `404` | [`ErrorResponse`](#schema-errorresponse) | Not Found |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Validation Error |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": null,
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

### Web Search

AI-powered web search. The assistant decides for itself whether a question needs the live web, searches only when it does, and answers from the retrieved sources.

#### `POST /api/v1/search`

**Ask a question, searched only if needed**

Authentication: Bearer token required

The assistant decides for itself whether the question needs the live web.

`Hi` and `My name is John` are answered directly; `latest iPhone`, `who won today's match` and `current Bitcoin price` are searched first. Obvious cases are settled by rule without a model call; the rest go to a small classifier.

When a search runs, results are cached, de-duplicated and ranked by relevance, freshness and domain authority before the top sources are given to the model, which answers in its own words and ends with a `Sources:` list. Raw provider output is never returned to the client as the answer.

A search failure degrades the turn rather than failing it: the assistant answers from what it knows and `decision.needs_search` still reports that a search was wanted.

**Request body** (`application/json`, `SearchRequest`)

| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `message` | string | yes | The user's message. min length `1`, max length `500` |
| `conversation_id` | string (uuid) \| null | no | Conversation to continue; omit to start a new one. |
| `force_search` | boolean | no | Search without asking the classifier first. default `False` |
| `search_enabled` | boolean | no | Set to `false` to answer without ever searching. default `True` |
| `places_enabled` | boolean | no | Set to `false` to answer without ever looking for nearby places. default `True` |
| `latitude` | number \| null | no | Where the user is, for nearby searches. |
| `longitude` | number \| null | no | Where the user is, for nearby searches. |
| `category` | `web` \| `news` \| `technology` \| `programming` \| `company` \| `product` \| `medical` \| `education` \| `travel` \| `finance` \| `sports` \| `science` \| `chat` \| `map` \| `business` \| `property` \| `hotel` \| `restaurant` \| `plumber` \| `electrician` \| `other` \| null | no | Force a topical category instead of classifying one. |
| `max_results` | integer \| null | no | Number of sources to retrieve. |
| `model` | string \| null | no | Model override for the answer. |

**Example request**

```json
{
  "message": "Is this still available?",
  "conversation_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
  "force_search": false,
  "search_enabled": true,
  "places_enabled": true,
  "latitude": 1.0,
  "longitude": 1.0,
  "category": "web",
  "max_results": 1.0,
  "model": "string"
}
```

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`SearchResponse`](#schema-searchresponse) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `404` | [`ErrorResponse`](#schema-errorresponse) | Not Found |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Validation Error |
| `429` | [`ErrorResponse`](#schema-errorresponse) | Too Many Requests |
| `502` | [`ErrorResponse`](#schema-errorresponse) | Bad Gateway |
| `503` | [`ErrorResponse`](#schema-errorresponse) | Service Unavailable |
| `504` | [`ErrorResponse`](#schema-errorresponse) | Gateway Timeout |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "conversation_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
    "title": "3 Bed Apartment in Gulberg",
    "answer": "string",
    "message": {
      "id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
      "created_at": "2026-08-06T18:20:11.482Z",
      "updated_at": "2026-08-06T18:20:11.482Z",
      "conversation_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
      "role": "system",
      "content": "Is this still available?",
      "token_count": 1,
      "model": "string",
      "latency_ms": 1,
      "attachments": [
        {
          "filename": "floor-plan.png",
          "height": 1200,
          "mime_type": "image/png",
          "size_bytes": 248130,
          "url": "/media/attachments/8f3a21c4.png",
          "width": 1600
        }
      ],
      "metadata": {},
      "edited": false,
      "edited_at": "2026-08-06T18:20:11.482Z",
      "previous_versions": [
        {
          "content": "Is this still available?",
          "replaced_at": "string"
        }
      ],
      "superseded_by_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
    },
    "user_message": {
      "id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
      "created_at": "2026-08-06T18:20:11.482Z",
      "updated_at": "2026-08-06T18:20:11.482Z",
      "conversation_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
      "role": "system",
      "content": "Is this still available?",
      "token_count": 1,
      "model": "string",
      "latency_ms": 1,
      "attachments": [
        {
          "filename": "floor-plan.png",
          "height": 1200,
          "mime_type": "image/png",
          "size_bytes": 248130,
          "url": "/media/attachments/8f3a21c4.png",
          "width": 1600
        }
      ],
      "metadata": {},
      "edited": false,
      "edited_at": "2026-08-06T18:20:11.482Z",
      "previous_versions": [
        {
          "content": "Is this still available?",
          "replaced_at": "string"
        }
      ],
      "superseded_by_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
    },
    "decision": {
      "needs_search": true,
      "category": "web",
      "query": "3 bed apartment in Lahore",
      "reason": "string",
      "confidence": 0.0,
      "decided_by": "rule"
    },
    "results": [
      {
        "title": "3 Bed Apartment in Gulberg",
        "url": "https://queryly.pk/example",
        "domain": "string",
        "snippet": "",
        "published_at": "2026-08-06T18:20:11.482Z",
        "relevance": 0.0,
        "freshness": 0.0,
        "authority": 0.0,
        "rank_score": 0.0,
        "provider": "tavily"
      }
    ],
    "provider": "string",
    "cached": false,
    "search_duration_ms": 0.0,
    "model": "string",
    "usage": {
      "prompt_tokens": 1,
      "completion_tokens": 1,
      "total_tokens": 1,
      "estimated": false
    },
    "latency_ms": 1.0,
    "created": true,
    "place_intent": {
      "needs_places": true,
      "category": "plumber",
      "keyword": "string",
      "radius_meters": 1,
      "reason": "string",
      "confidence": 0.0,
      "decided_by": "rule"
    },
    "places": [
      {
        "name": "Ayesha Khan",
        "category": "plumber",
        "osm_type": "string",
        "osm_id": 1,
        "latitude": 1.0,
        "longitude": 1.0,
        "address": "Gulberg III, Lahore",
        "city": "Lahore",
        "distance_meters": 1.0,
        "osm_url": "string",
        "phone": "+92 300 1234567",
        "website": "string",
        "opening_hours": {
          "raw": "string",
          "open_now": true
        },
        "rating": 1.0,
        "completeness": 0.0,
        "popularity": 0.0,
        "rank_score": 0.0,
        "tags": {}
      }
    ],
    "center": {
      "latitude": 1.0,
      "longitude": 1.0
    },
    "location_required": false
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `POST /api/v1/search/stream`

**Ask a question and stream the answer**

Authentication: Bearer token required

The assistant decides for itself whether the question needs the live web.

`Hi` and `My name is John` are answered directly; `latest iPhone`, `who won today's match` and `current Bitcoin price` are searched first. Obvious cases are settled by rule without a model call; the rest go to a small classifier.

When a search runs, results are cached, de-duplicated and ranked by relevance, freshness and domain authority before the top sources are given to the model, which answers in its own words and ends with a `Sources:` list. Raw provider output is never returned to the client as the answer.

A search failure degrades the turn rather than failing it: the assistant answers from what it knows and `decision.needs_search` still reports that a search was wanted.

The reply arrives as **server-sent events** (`text/event-stream`). Each line is `data: <json>` carrying an `event` field:

- `decision` — whether the web will be consulted, and why.
- `sources` — the ranked sources, sent before the first token so the client can render citations immediately.
- `start`, `delta`, `done`, `error` — the chat stream's own events.

The stream closes with `data: [DONE]`.

**Request body** (`application/json`, `SearchRequest`)

| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `message` | string | yes | The user's message. min length `1`, max length `500` |
| `conversation_id` | string (uuid) \| null | no | Conversation to continue; omit to start a new one. |
| `force_search` | boolean | no | Search without asking the classifier first. default `False` |
| `search_enabled` | boolean | no | Set to `false` to answer without ever searching. default `True` |
| `places_enabled` | boolean | no | Set to `false` to answer without ever looking for nearby places. default `True` |
| `latitude` | number \| null | no | Where the user is, for nearby searches. |
| `longitude` | number \| null | no | Where the user is, for nearby searches. |
| `category` | `web` \| `news` \| `technology` \| `programming` \| `company` \| `product` \| `medical` \| `education` \| `travel` \| `finance` \| `sports` \| `science` \| `chat` \| `map` \| `business` \| `property` \| `hotel` \| `restaurant` \| `plumber` \| `electrician` \| `other` \| null | no | Force a topical category instead of classifying one. |
| `max_results` | integer \| null | no | Number of sources to retrieve. |
| `model` | string \| null | no | Model override for the answer. |

**Example request**

```json
{
  "message": "Is this still available?",
  "conversation_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
  "force_search": false,
  "search_enabled": true,
  "places_enabled": true,
  "latitude": 1.0,
  "longitude": 1.0,
  "category": "web",
  "max_results": 1.0,
  "model": "string"
}
```

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | — | A stream of server-sent events. |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `404` | [`ErrorResponse`](#schema-errorresponse) | Not Found |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Validation Error |
| `429` | [`ErrorResponse`](#schema-errorresponse) | Too Many Requests |
| `502` | [`ErrorResponse`](#schema-errorresponse) | Bad Gateway |
| `503` | [`ErrorResponse`](#schema-errorresponse) | Service Unavailable |
| `504` | [`ErrorResponse`](#schema-errorresponse) | Gateway Timeout |

#### `GET /api/v1/search/history`

**List my searches**

Authentication: Bearer token required

Returns the searches the signed-in user has run, newest first, with pagination metadata in `meta.pagination`.

Only searches that actually reached a provider are recorded — messages answered without the web are not, and map searches appear under `/location/history` instead.

Filter with `provider` (which upstream answered), `cached` (whether the answer avoided an upstream call), and `since`/`until` to bound the period. Pass `q` to match the query text, or `sort_by`/`sort_order` (`created_at`, `query`, `search_type`, `duration_ms`, `result_count`) to change the ordering.

**Query parameters**

| Name | Type | Required | Notes |
| --- | --- | --- | --- |
| `q` | string \| null | no | Free-text query search. |
| `provider` | string \| null | no | Keep only this provider's entries. |
| `cached` | boolean \| null | no | Keep only cached, or only uncached, entries. |
| `since` | string (date-time) \| null | no | Keep only entries at or after this instant (UTC). |
| `until` | string (date-time) \| null | no | Keep only entries at or before this instant (UTC). |
| `page` | integer | no | 1-based page number. min `1`, default `1` |
| `page_size` | integer | no | Number of items per page. min `1`, max `100`, default `20` |
| `sort_by` | string \| null | no | Field name to sort by. |
| `sort_order` | `asc` \| `desc` | no | Sort direction. default `asc` |

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | array of [`SearchHistoryResponse`](#schema-searchhistoryresponse) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Validation Error |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": [
    {
      "id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
      "created_at": "2026-08-06T18:20:11.482Z",
      "updated_at": "2026-08-06T18:20:11.482Z",
      "user_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
      "conversation_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
      "query": "3 bed apartment in Lahore",
      "search_type": "web",
      "provider": "string",
      "result_count": 1,
      "duration_ms": 1,
      "cached": true
    }
  ],
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `DELETE /api/v1/search/history`

**Clear my search history**

Authentication: Bearer token required

Deletes every search the signed-in user has recorded. The conversations those searches informed are left untouched.

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`SearchDeletionResult`](#schema-searchdeletionresult) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "deleted": 1
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `GET /api/v1/search/history/statistics`

**My search statistics**

Authentication: Bearer token required

Returns how many searches were run, how many were cached, and the top queries.

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`SearchHistoryStats`](#schema-searchhistorystats) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "total": 1,
    "cached": 1,
    "by_type": {},
    "top_queries": [
      "string"
    ]
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `DELETE /api/v1/search/history/{entry_id}`

**Delete one search**

Authentication: Bearer token required

Removes a single entry from the signed-in user's search history. An entry belonging to someone else — or a map search, which lives under `/location/history` — answers `404`.

**Path parameters**

| Name | Type | Required | Notes |
| --- | --- | --- | --- |
| `entry_id` | string (uuid) | yes | History entry identifier. |

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | null | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `404` | [`ErrorResponse`](#schema-errorresponse) | Not Found |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Validation Error |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": null,
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

### AI Chat

Conversational AI backed by Groq: send a message and receive a completion, either in one response or streamed token by token, with the whole exchange persisted as a conversation.

#### `POST /api/v1/chat`

**Send a message**

Authentication: Bearer token required

Sends a message to the assistant and waits for the complete reply.

Omit `conversation_id` to start a new conversation — its title is derived from the message — or supply one to continue an existing thread. Both messages are persisted before the response returns, and the conversation's running token totals are updated.

Model, temperature and length may be overridden per request; otherwise the configured defaults apply.

**Request body** (`application/json`, `ChatRequest`)

| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `message` | string | yes | The user's message. min length `1` |
| `conversation_id` | string (uuid) \| null | no | Conversation to continue; omit to start a new one. |
| `model` | string \| null | no | Model override for this request. |
| `temperature` | number \| null | no | Sampling temperature override. |
| `max_tokens` | integer \| null | no | Completion length override. |
| `title` | string \| null | no | Title for a new conversation; derived from the message when omitted. |

**Example request**

```json
{
  "message": "Is this still available?",
  "conversation_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
  "model": "string",
  "temperature": 1.0,
  "max_tokens": 1,
  "title": "3 Bed Apartment in Gulberg"
}
```

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`ChatResponse`](#schema-chatresponse) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `404` | [`ErrorResponse`](#schema-errorresponse) | Not Found |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Validation Error |
| `429` | [`ErrorResponse`](#schema-errorresponse) | Too Many Requests |
| `502` | [`ErrorResponse`](#schema-errorresponse) | Bad Gateway |
| `503` | [`ErrorResponse`](#schema-errorresponse) | Service Unavailable |
| `504` | [`ErrorResponse`](#schema-errorresponse) | Gateway Timeout |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "conversation_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
    "title": "3 Bed Apartment in Gulberg",
    "message": {
      "id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
      "created_at": "2026-08-06T18:20:11.482Z",
      "updated_at": "2026-08-06T18:20:11.482Z",
      "conversation_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
      "role": "system",
      "content": "Is this still available?",
      "token_count": 1,
      "model": "string",
      "latency_ms": 1,
      "attachments": [
        {
          "filename": "floor-plan.png",
          "height": 1200,
          "mime_type": "image/png",
          "size_bytes": 248130,
          "url": "/media/attachments/8f3a21c4.png",
          "width": 1600
        }
      ],
      "metadata": {},
      "edited": false,
      "edited_at": "2026-08-06T18:20:11.482Z",
      "previous_versions": [
        {
          "content": "Is this still available?",
          "replaced_at": "string"
        }
      ],
      "superseded_by_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
    },
    "user_message": {
      "id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
      "created_at": "2026-08-06T18:20:11.482Z",
      "updated_at": "2026-08-06T18:20:11.482Z",
      "conversation_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
      "role": "system",
      "content": "Is this still available?",
      "token_count": 1,
      "model": "string",
      "latency_ms": 1,
      "attachments": [
        {
          "filename": "floor-plan.png",
          "height": 1200,
          "mime_type": "image/png",
          "size_bytes": 248130,
          "url": "/media/attachments/8f3a21c4.png",
          "width": 1600
        }
      ],
      "metadata": {},
      "edited": false,
      "edited_at": "2026-08-06T18:20:11.482Z",
      "previous_versions": [
        {
          "content": "Is this still available?",
          "replaced_at": "string"
        }
      ],
      "superseded_by_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
    },
    "model": "string",
    "usage": {
      "prompt_tokens": 1,
      "completion_tokens": 1,
      "total_tokens": 1,
      "estimated": false
    },
    "finish_reason": "string",
    "latency_ms": 1.0,
    "created": true
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `POST /api/v1/chat/stream`

**Send a message and stream the reply**

Authentication: Bearer token required

Same as `POST /chat`, but the reply arrives token by token as **server-sent events** (`text/event-stream`).

Each line is `data: <json>`, and every payload carries an `event` field:

- `start` — the conversation id, title and model, sent before any token; the user's message is already persisted at this point.
- `delta` — a `content` fragment to append to the reply.
- `done` — the stored reply's id and the exchange's token usage.
- `error` — a failure that occurred after the stream began; the HTTP status is already `200` by then, so the code appears here instead.

The stream closes with `data: [DONE]`. Because this endpoint does not return JSON, it is the one place that does not use the standard response envelope.

**Request body** (`application/json`, `ChatRequest`)

| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `message` | string | yes | The user's message. min length `1` |
| `conversation_id` | string (uuid) \| null | no | Conversation to continue; omit to start a new one. |
| `model` | string \| null | no | Model override for this request. |
| `temperature` | number \| null | no | Sampling temperature override. |
| `max_tokens` | integer \| null | no | Completion length override. |
| `title` | string \| null | no | Title for a new conversation; derived from the message when omitted. |

**Example request**

```json
{
  "message": "Is this still available?",
  "conversation_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
  "model": "string",
  "temperature": 1.0,
  "max_tokens": 1,
  "title": "3 Bed Apartment in Gulberg"
}
```

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | — | A stream of server-sent events. |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `404` | [`ErrorResponse`](#schema-errorresponse) | Not Found |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Validation Error |
| `429` | [`ErrorResponse`](#schema-errorresponse) | Too Many Requests |
| `502` | [`ErrorResponse`](#schema-errorresponse) | Bad Gateway |
| `503` | [`ErrorResponse`](#schema-errorresponse) | Service Unavailable |
| `504` | [`ErrorResponse`](#schema-errorresponse) | Gateway Timeout |

#### `GET /api/v1/chat/conversations`

**List my conversations**

Authentication: Bearer token required

Returns the signed-in user's conversations, most recently active first, with pagination metadata in `meta.pagination`.

Pass `q` to match titles, or `sort_by`/`sort_order` (`created_at`, `updated_at`, `title`, `last_message_at`) to override the activity ordering.

**Query parameters**

| Name | Type | Required | Notes |
| --- | --- | --- | --- |
| `q` | string \| null | no | Free-text title search. |
| `archived` | boolean \| null | no | Show only archived threads, or only unarchived ones. default `False` |
| `pinned` | boolean \| null | no | Show only pinned threads. |
| `page` | integer | no | 1-based page number. min `1`, default `1` |
| `page_size` | integer | no | Number of items per page. min `1`, max `100`, default `20` |
| `sort_by` | string \| null | no | Field name to sort by. |
| `sort_order` | `asc` \| `desc` | no | Sort direction. default `asc` |

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | array of [`ConversationResponse`](#schema-conversationresponse) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Validation Error |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": [
    {
      "id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
      "created_at": "2026-08-06T18:20:11.482Z",
      "updated_at": "2026-08-06T18:20:11.482Z",
      "user_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
      "title": "3 Bed Apartment in Gulberg",
      "model": "string",
      "message_count": 0,
      "usage": {
        "prompt_tokens": 1,
        "completion_tokens": 1,
        "total_tokens": 1,
        "estimated": false
      },
      "last_message_at": "2026-08-06T18:20:11.482Z",
      "is_pinned": false,
      "is_archived": false,
      "archived_at": "2026-08-06T18:20:11.482Z"
    }
  ],
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `POST /api/v1/chat/conversations`

**Create a conversation**

Authentication: Bearer token required

Opens an empty conversation and returns it.

Most clients do not need this: sending a message without a `conversation_id` creates one and titles it from the message, in a single round trip. Use this when the thread must exist before the user has typed anything — a new-chat screen that needs somewhere to attach a file, for instance.

An empty conversation is swept away by the retention job if nothing is ever said in it, so an abandoned one does not linger in the sidebar.

**Request body** (`application/json`)

**Example request**

```json
{
  "title": "Apartment search"
}
```

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `201` | [`ConversationResponse`](#schema-conversationresponse) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Validation Error |

**Example response** (`201`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
    "created_at": "2026-08-06T18:20:11.482Z",
    "updated_at": "2026-08-06T18:20:11.482Z",
    "user_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
    "title": "3 Bed Apartment in Gulberg",
    "model": "string",
    "message_count": 0,
    "usage": {
      "prompt_tokens": 1,
      "completion_tokens": 1,
      "total_tokens": 1,
      "estimated": false
    },
    "last_message_at": "2026-08-06T18:20:11.482Z",
    "is_pinned": false,
    "is_archived": false,
    "archived_at": "2026-08-06T18:20:11.482Z"
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `DELETE /api/v1/chat/conversations`

**Delete all my conversations**

Authentication: Bearer token required

Deletes every conversation the signed-in user owns, and by cascade every message in them. This cannot be undone.

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`DeletionResult`](#schema-deletionresult) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "deleted": 1
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `GET /api/v1/chat/conversations/statistics`

**My chat usage**

Authentication: Bearer token required

Returns conversation, message and token counts for the signed-in user.

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`ConversationStats`](#schema-conversationstats) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "conversations": 1,
    "messages": 1,
    "total_tokens": 1,
    "by_role": {},
    "archived": 0,
    "pinned": 0
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `GET /api/v1/chat/conversations/{conversation_id}`

**Get a conversation**

Authentication: Bearer token required

Returns a conversation with a page of its transcript, oldest message first. Pagination metadata for the messages is in `meta.pagination`.

A conversation owned by another account reports `404`.

**Path parameters**

| Name | Type | Required | Notes |
| --- | --- | --- | --- |
| `conversation_id` | string (uuid) | yes | Conversation identifier. |

**Query parameters**

| Name | Type | Required | Notes |
| --- | --- | --- | --- |
| `page` | integer | no | 1-based page number. min `1`, default `1` |
| `page_size` | integer | no | Number of items per page. min `1`, max `100`, default `20` |
| `sort_by` | string \| null | no | Field name to sort by. |
| `sort_order` | `asc` \| `desc` | no | Sort direction. default `asc` |

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`ConversationDetailResponse`](#schema-conversationdetailresponse) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `404` | [`ErrorResponse`](#schema-errorresponse) | Not Found |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Validation Error |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
    "created_at": "2026-08-06T18:20:11.482Z",
    "updated_at": "2026-08-06T18:20:11.482Z",
    "user_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
    "title": "3 Bed Apartment in Gulberg",
    "model": "string",
    "message_count": 0,
    "usage": {
      "prompt_tokens": 1,
      "completion_tokens": 1,
      "total_tokens": 1,
      "estimated": false
    },
    "last_message_at": "2026-08-06T18:20:11.482Z",
    "is_pinned": false,
    "is_archived": false,
    "archived_at": "2026-08-06T18:20:11.482Z",
    "messages": [
      {
        "id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
        "created_at": "2026-08-06T18:20:11.482Z",
        "updated_at": "2026-08-06T18:20:11.482Z",
        "conversation_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
        "role": "system",
        "content": "Is this still available?",
        "token_count": 1,
        "model": "string",
        "latency_ms": 1,
        "attachments": [
          {
            "filename": "floor-plan.png",
            "height": 1200,
            "mime_type": "image/png",
            "size_bytes": 248130,
            "url": "/media/attachments/8f3a21c4.png",
            "width": 1600
          }
        ],
        "metadata": {},
        "edited": false,
        "edited_at": "2026-08-06T18:20:11.482Z",
        "previous_versions": [
          {
            "content": {},
            "replaced_at": {}
          }
        ],
        "superseded_by_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
      }
    ]
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `PATCH /api/v1/chat/conversations/{conversation_id}`

**Rename a conversation**

Authentication: Bearer token required

Gives a conversation a new title. Only its owner may rename it.

**Path parameters**

| Name | Type | Required | Notes |
| --- | --- | --- | --- |
| `conversation_id` | string (uuid) | yes | Conversation identifier. |

**Request body** (`application/json`, `RenameConversationRequest`)

| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `title` | string | yes | The new title. min length `1`, max length `255` |

**Example request**

```json
{
  "title": "Database indexing notes"
}
```

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`ConversationResponse`](#schema-conversationresponse) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `404` | [`ErrorResponse`](#schema-errorresponse) | Not Found |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Validation Error |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
    "created_at": "2026-08-06T18:20:11.482Z",
    "updated_at": "2026-08-06T18:20:11.482Z",
    "user_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
    "title": "3 Bed Apartment in Gulberg",
    "model": "string",
    "message_count": 0,
    "usage": {
      "prompt_tokens": 1,
      "completion_tokens": 1,
      "total_tokens": 1,
      "estimated": false
    },
    "last_message_at": "2026-08-06T18:20:11.482Z",
    "is_pinned": false,
    "is_archived": false,
    "archived_at": "2026-08-06T18:20:11.482Z"
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `DELETE /api/v1/chat/conversations/{conversation_id}`

**Delete a conversation**

Authentication: Bearer token required

Deletes a conversation and, by cascade, every message in it. Only its owner may delete it.

**Path parameters**

| Name | Type | Required | Notes |
| --- | --- | --- | --- |
| `conversation_id` | string (uuid) | yes | Conversation identifier. |

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`DeletionResult`](#schema-deletionresult) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `404` | [`ErrorResponse`](#schema-errorresponse) | Not Found |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Validation Error |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "deleted": 1
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `POST /api/v1/chat/conversations/{conversation_id}/archive`

**Archive a conversation**

Authentication: Bearer token required

Hides a finished conversation from the default listing without deleting it — the middle ground between keeping it in the way and losing it. Archiving also unpins the thread: a hidden conversation pinned to the top of a list nobody sees is a contradiction.

Pass `archived=true` to `GET /chat/conversations` to see them again, or restore one with `POST /chat/conversations/{conversation_id}/restore`.

**Path parameters**

| Name | Type | Required | Notes |
| --- | --- | --- | --- |
| `conversation_id` | string (uuid) | yes | Conversation identifier. |

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`ConversationResponse`](#schema-conversationresponse) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `404` | [`ErrorResponse`](#schema-errorresponse) | Not Found |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Validation Error |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
    "created_at": "2026-08-06T18:20:11.482Z",
    "updated_at": "2026-08-06T18:20:11.482Z",
    "user_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
    "title": "3 Bed Apartment in Gulberg",
    "model": "string",
    "message_count": 0,
    "usage": {
      "prompt_tokens": 1,
      "completion_tokens": 1,
      "total_tokens": 1,
      "estimated": false
    },
    "last_message_at": "2026-08-06T18:20:11.482Z",
    "is_pinned": false,
    "is_archived": false,
    "archived_at": "2026-08-06T18:20:11.482Z"
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `POST /api/v1/chat/conversations/{conversation_id}/restore`

**Restore an archived conversation**

Authentication: Bearer token required

Returns an archived conversation to the default listing.

**Path parameters**

| Name | Type | Required | Notes |
| --- | --- | --- | --- |
| `conversation_id` | string (uuid) | yes | Conversation identifier. |

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`ConversationResponse`](#schema-conversationresponse) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `404` | [`ErrorResponse`](#schema-errorresponse) | Not Found |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Validation Error |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
    "created_at": "2026-08-06T18:20:11.482Z",
    "updated_at": "2026-08-06T18:20:11.482Z",
    "user_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
    "title": "3 Bed Apartment in Gulberg",
    "model": "string",
    "message_count": 0,
    "usage": {
      "prompt_tokens": 1,
      "completion_tokens": 1,
      "total_tokens": 1,
      "estimated": false
    },
    "last_message_at": "2026-08-06T18:20:11.482Z",
    "is_pinned": false,
    "is_archived": false,
    "archived_at": "2026-08-06T18:20:11.482Z"
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `POST /api/v1/chat/conversations/{conversation_id}/pin`

**Pin a conversation**

Authentication: Bearer token required

Pins a conversation to the top of the listing, whatever its last activity. Archiving a thread unpins it.

**Path parameters**

| Name | Type | Required | Notes |
| --- | --- | --- | --- |
| `conversation_id` | string (uuid) | yes | Conversation identifier. |

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`ConversationResponse`](#schema-conversationresponse) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `404` | [`ErrorResponse`](#schema-errorresponse) | Not Found |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Validation Error |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
    "created_at": "2026-08-06T18:20:11.482Z",
    "updated_at": "2026-08-06T18:20:11.482Z",
    "user_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
    "title": "3 Bed Apartment in Gulberg",
    "model": "string",
    "message_count": 0,
    "usage": {
      "prompt_tokens": 1,
      "completion_tokens": 1,
      "total_tokens": 1,
      "estimated": false
    },
    "last_message_at": "2026-08-06T18:20:11.482Z",
    "is_pinned": false,
    "is_archived": false,
    "archived_at": "2026-08-06T18:20:11.482Z"
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `PUT /api/v1/chat/conversations/{conversation_id}/pin`

**Set the pinned state**

Authentication: Bearer token required

Pins or unpins a conversation according to the `pinned` field. `POST .../pin` and `POST .../unpin` do the same thing without a body and are usually easier to call.

Pinned conversations sort above everything else in the listing, whatever their last activity. Archiving a thread unpins it.

**Path parameters**

| Name | Type | Required | Notes |
| --- | --- | --- | --- |
| `conversation_id` | string (uuid) | yes | Conversation identifier. |

**Request body** (`application/json`, `ConversationStateRequest`)

| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `pinned` | boolean | yes | Whether the thread should be pinned to the top. |

**Example request**

```json
{
  "pinned": true
}
```

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`ConversationResponse`](#schema-conversationresponse) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `404` | [`ErrorResponse`](#schema-errorresponse) | Not Found |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Validation Error |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
    "created_at": "2026-08-06T18:20:11.482Z",
    "updated_at": "2026-08-06T18:20:11.482Z",
    "user_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
    "title": "3 Bed Apartment in Gulberg",
    "model": "string",
    "message_count": 0,
    "usage": {
      "prompt_tokens": 1,
      "completion_tokens": 1,
      "total_tokens": 1,
      "estimated": false
    },
    "last_message_at": "2026-08-06T18:20:11.482Z",
    "is_pinned": false,
    "is_archived": false,
    "archived_at": "2026-08-06T18:20:11.482Z"
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `POST /api/v1/chat/conversations/{conversation_id}/unpin`

**Unpin a conversation**

Authentication: Bearer token required

Returns a pinned conversation to the normal activity ordering.

**Path parameters**

| Name | Type | Required | Notes |
| --- | --- | --- | --- |
| `conversation_id` | string (uuid) | yes | Conversation identifier. |

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`ConversationResponse`](#schema-conversationresponse) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `404` | [`ErrorResponse`](#schema-errorresponse) | Not Found |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Validation Error |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
    "created_at": "2026-08-06T18:20:11.482Z",
    "updated_at": "2026-08-06T18:20:11.482Z",
    "user_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
    "title": "3 Bed Apartment in Gulberg",
    "model": "string",
    "message_count": 0,
    "usage": {
      "prompt_tokens": 1,
      "completion_tokens": 1,
      "total_tokens": 1,
      "estimated": false
    },
    "last_message_at": "2026-08-06T18:20:11.482Z",
    "is_pinned": false,
    "is_archived": false,
    "archived_at": "2026-08-06T18:20:11.482Z"
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `GET /api/v1/chat/messages/{conversation_id}`

**Read a transcript**

Authentication: Bearer token required

Returns a page of one conversation's messages, **oldest first** — a transcript is read top to bottom, which is the opposite of the newest-first ordering used elsewhere.

Each message carries its Markdown body, the model and latency for an assistant reply, any attachments, and its revision history: `edited` with `previous_versions` when the body was rewritten, and `superseded_by_id` when a newer generation replaced it.

A client that wants only the current thread should skip messages carrying `superseded_by_id`; one offering “show other attempts” keeps them.

**Path parameters**

| Name | Type | Required | Notes |
| --- | --- | --- | --- |
| `conversation_id` | string (uuid) | yes | Conversation identifier. |

**Query parameters**

| Name | Type | Required | Notes |
| --- | --- | --- | --- |
| `page` | integer | no | 1-based page number. min `1`, default `1` |
| `page_size` | integer | no | Number of items per page. min `1`, max `100`, default `20` |
| `sort_by` | string \| null | no | Field name to sort by. |
| `sort_order` | `asc` \| `desc` | no | Sort direction. default `asc` |

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | array of [`MessageResponse`](#schema-messageresponse) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `404` | [`ErrorResponse`](#schema-errorresponse) | Not Found |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Validation Error |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": [
    {
      "id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
      "created_at": "2026-08-06T18:20:11.482Z",
      "updated_at": "2026-08-06T18:20:11.482Z",
      "conversation_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
      "role": "system",
      "content": "Is this still available?",
      "token_count": 1,
      "model": "string",
      "latency_ms": 1,
      "attachments": [
        {
          "filename": "floor-plan.png",
          "height": 1200,
          "mime_type": "image/png",
          "size_bytes": 248130,
          "url": "/media/attachments/8f3a21c4.png",
          "width": 1600
        }
      ],
      "metadata": {},
      "edited": false,
      "edited_at": "2026-08-06T18:20:11.482Z",
      "previous_versions": [
        {
          "content": "Is this still available?",
          "replaced_at": "string"
        }
      ],
      "superseded_by_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
    }
  ],
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `PATCH /api/v1/chat/messages/{message_id}`

**Edit a message and re-answer**

Authentication: Bearer token required

Rewrites one of the signed-in user's own messages and produces a new reply to it.

**Nothing is deleted.** The original body is kept in the message's `previous_versions`, and every assistant reply that followed is marked with `superseded_by_id` pointing at the new one — those replies answered a question that was never asked in that form.

The prompt is rebuilt from the thread up to and including the edited message, so a superseded reply never conditions its own replacement.

Only messages you wrote can be edited; an assistant reply is regenerated instead, and asking to edit one returns a 400.

**Path parameters**

| Name | Type | Required | Notes |
| --- | --- | --- | --- |
| `message_id` | string (uuid) | yes | Message identifier. |

**Request body** (`application/json`, `EditMessageRequest`)

| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `content` | string | yes | The new body. min length `1` |
| `model` | string \| null | no | Model override for the new reply. |
| `temperature` | number \| null | no | Sampling temperature for the new reply. |
| `max_tokens` | integer \| null | no | Cap on the new reply's length. |

**Example request**

```json
{
  "content": "Actually, make that a 4-bedroom house in Lahore."
}
```

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`ChatResponse`](#schema-chatresponse) | Successful Response |
| `400` | [`ErrorResponse`](#schema-errorresponse) | Bad Request |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `404` | [`ErrorResponse`](#schema-errorresponse) | Not Found |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Validation Error |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "conversation_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
    "title": "3 Bed Apartment in Gulberg",
    "message": {
      "id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
      "created_at": "2026-08-06T18:20:11.482Z",
      "updated_at": "2026-08-06T18:20:11.482Z",
      "conversation_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
      "role": "system",
      "content": "Is this still available?",
      "token_count": 1,
      "model": "string",
      "latency_ms": 1,
      "attachments": [
        {
          "filename": "floor-plan.png",
          "height": 1200,
          "mime_type": "image/png",
          "size_bytes": 248130,
          "url": "/media/attachments/8f3a21c4.png",
          "width": 1600
        }
      ],
      "metadata": {},
      "edited": false,
      "edited_at": "2026-08-06T18:20:11.482Z",
      "previous_versions": [
        {
          "content": "Is this still available?",
          "replaced_at": "string"
        }
      ],
      "superseded_by_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
    },
    "user_message": {
      "id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
      "created_at": "2026-08-06T18:20:11.482Z",
      "updated_at": "2026-08-06T18:20:11.482Z",
      "conversation_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
      "role": "system",
      "content": "Is this still available?",
      "token_count": 1,
      "model": "string",
      "latency_ms": 1,
      "attachments": [
        {
          "filename": "floor-plan.png",
          "height": 1200,
          "mime_type": "image/png",
          "size_bytes": 248130,
          "url": "/media/attachments/8f3a21c4.png",
          "width": 1600
        }
      ],
      "metadata": {},
      "edited": false,
      "edited_at": "2026-08-06T18:20:11.482Z",
      "previous_versions": [
        {
          "content": "Is this still available?",
          "replaced_at": "string"
        }
      ],
      "superseded_by_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
    },
    "model": "string",
    "usage": {
      "prompt_tokens": 1,
      "completion_tokens": 1,
      "total_tokens": 1,
      "estimated": false
    },
    "finish_reason": "string",
    "latency_ms": 1.0,
    "created": true
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `POST /api/v1/chat/messages/{conversation_id}/regenerate`

**Regenerate the last reply**

Authentication: Bearer token required

Answers the most recent question again and returns the new reply.

**The previous reply is kept**, marked with `superseded_by_id` pointing at the replacement, so a user can compare the two — which is usually why they regenerated in the first place.

Raise `temperature` to get a genuinely different answer: at zero the model will mostly repeat itself.

A conversation with no assistant reply yet returns a 409.

**Path parameters**

| Name | Type | Required | Notes |
| --- | --- | --- | --- |
| `conversation_id` | string (uuid) | yes | Conversation identifier. |

**Request body** (`application/json`)

**Example request**

```json
{
  "model": "string",
  "temperature": 1.0,
  "max_tokens": 1
}
```

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`ChatResponse`](#schema-chatresponse) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `404` | [`ErrorResponse`](#schema-errorresponse) | Not Found |
| `409` | [`ErrorResponse`](#schema-errorresponse) | Conflict |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Validation Error |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "conversation_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
    "title": "3 Bed Apartment in Gulberg",
    "message": {
      "id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
      "created_at": "2026-08-06T18:20:11.482Z",
      "updated_at": "2026-08-06T18:20:11.482Z",
      "conversation_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
      "role": "system",
      "content": "Is this still available?",
      "token_count": 1,
      "model": "string",
      "latency_ms": 1,
      "attachments": [
        {
          "filename": "floor-plan.png",
          "height": 1200,
          "mime_type": "image/png",
          "size_bytes": 248130,
          "url": "/media/attachments/8f3a21c4.png",
          "width": 1600
        }
      ],
      "metadata": {},
      "edited": false,
      "edited_at": "2026-08-06T18:20:11.482Z",
      "previous_versions": [
        {
          "content": "Is this still available?",
          "replaced_at": "string"
        }
      ],
      "superseded_by_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
    },
    "user_message": {
      "id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
      "created_at": "2026-08-06T18:20:11.482Z",
      "updated_at": "2026-08-06T18:20:11.482Z",
      "conversation_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
      "role": "system",
      "content": "Is this still available?",
      "token_count": 1,
      "model": "string",
      "latency_ms": 1,
      "attachments": [
        {
          "filename": "floor-plan.png",
          "height": 1200,
          "mime_type": "image/png",
          "size_bytes": 248130,
          "url": "/media/attachments/8f3a21c4.png",
          "width": 1600
        }
      ],
      "metadata": {},
      "edited": false,
      "edited_at": "2026-08-06T18:20:11.482Z",
      "previous_versions": [
        {
          "content": "Is this still available?",
          "replaced_at": "string"
        }
      ],
      "superseded_by_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
    },
    "model": "string",
    "usage": {
      "prompt_tokens": 1,
      "completion_tokens": 1,
      "total_tokens": 1,
      "estimated": false
    },
    "finish_reason": "string",
    "latency_ms": 1.0,
    "created": true
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `GET /api/v1/chat/search`

**Search my chats**

Authentication: Bearer token required

Searches the signed-in user's messages, newest first, with pagination metadata in `meta.pagination`.

Matching is case-insensitive and partial, over message bodies **and conversation titles** — someone searching `apartment` expects the thread they named “Apartment search” whether or not the word appears in a message.

Each hit carries the conversation it belongs to, so a result list can be rendered without a lookup per row. Narrow with `conversation_id` or `role`.

**Query parameters**

| Name | Type | Required | Notes |
| --- | --- | --- | --- |
| `q` | string | yes | Free-text term. min length `1`, max length `200` |
| `conversation_id` | string (uuid) \| null | no | Restrict to one conversation. |
| `role` | `system` \| `user` \| `assistant` \| `tool` \| null | no | Restrict to one author. |
| `page` | integer | no | 1-based page number. min `1`, default `1` |
| `page_size` | integer | no | Number of items per page. min `1`, max `100`, default `20` |
| `sort_by` | string \| null | no | Field name to sort by. |
| `sort_order` | `asc` \| `desc` | no | Sort direction. default `asc` |

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | array of [`MessageSearchHit`](#schema-messagesearchhit) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Validation Error |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": [
    {
      "message": {
        "id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
        "created_at": "2026-08-06T18:20:11.482Z",
        "updated_at": "2026-08-06T18:20:11.482Z",
        "conversation_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
        "role": "system",
        "content": "Is this still available?",
        "token_count": 1,
        "model": "string",
        "latency_ms": 1,
        "attachments": [
          {
            "filename": "floor-plan.png",
            "height": 1200,
            "mime_type": "image/png",
            "size_bytes": 248130,
            "url": "/media/attachments/8f3a21c4.png",
            "width": 1600
          }
        ],
        "metadata": {},
        "edited": false,
        "edited_at": "2026-08-06T18:20:11.482Z",
        "previous_versions": [
          {
            "content": {},
            "replaced_at": {}
          }
        ],
        "superseded_by_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
      },
      "conversation_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
      "conversation_title": "string"
    }
  ],
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `GET /api/v1/chat/usage`

**My model usage**

Authentication: Bearer token required

Returns what the signed-in user has consumed: prompt, completion and total tokens, how many completions were run, an estimated cost in USD, and a per-model breakdown.

Pass `days` to restrict the window to the last N days.

**The cost is an estimate.** It is computed from configured per-million-token rates, which change without notice; the provider's own invoice is the only authority. It is here to show a user roughly what they are using, not to bill them.

**Query parameters**

| Name | Type | Required | Notes |
| --- | --- | --- | --- |
| `days` | integer \| null | no | Restrict to the last N days. |

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`UsageSummaryResponse`](#schema-usagesummaryresponse) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Validation Error |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "prompt_tokens": 1,
    "completion_tokens": 1,
    "total_tokens": 1,
    "requests": 1,
    "estimated_cost": 1.0,
    "by_model": {}
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

### Favourites

Saving what matters: businesses and places, searches worth repeating, conversations worth returning to, properties, hotels and restaurants. A favourite stores which entity was saved, not a copy of it.

#### `GET /api/v1/favorites`

**List my favourites**

Authentication: Bearer token required

Returns the signed-in user's bookmarks, newest first, with pagination metadata in `meta.pagination`.

Filter with `type` to show one category, or pass `q` to match titles and provider identifiers. `sort_by` accepts `created_at`, `updated_at`, `title` and `type`.

**Query parameters**

| Name | Type | Required | Notes |
| --- | --- | --- | --- |
| `type` | `business` \| `place` \| `property` \| `hotel` \| `restaurant` \| `conversation` \| `search` \| `other` \| null | no | Restrict the listing to one category. |
| `q` | string \| null | no | Free-text search. |
| `page` | integer | no | 1-based page number. min `1`, default `1` |
| `page_size` | integer | no | Number of items per page. min `1`, max `100`, default `20` |
| `sort_by` | string \| null | no | Field name to sort by. |
| `sort_order` | `asc` \| `desc` | no | Sort direction. default `asc` |

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | array of [`FavoriteResponse`](#schema-favoriteresponse) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Validation Error |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": [
    {
      "id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
      "created_at": "2026-08-06T18:20:11.482Z",
      "updated_at": "2026-08-06T18:20:11.482Z",
      "user_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
      "title": "3 Bed Apartment in Gulberg",
      "type": "business",
      "external_id": "string",
      "metadata": {}
    }
  ],
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `POST /api/v1/favorites`

**Save a favourite**

Authentication: Bearer token required

Bookmarks an entity for the signed-in user: a business or place from OpenStreetMap, a search worth repeating, a conversation worth returning to, or a property, hotel or restaurant.

A favourite is a **pointer, not a copy**. It stores which entity was saved — `type` plus the provider's `external_id` — along with whatever payload you pass as `metadata`, so a list can be rendered later without calling that provider again.

Saving the same entity twice is not an error: the second call refreshes the title and payload. A place whose phone number changed should update the bookmark rather than fail with a conflict.

**Request body** (`application/json`, `AddFavoriteRequest`)

| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `title` | string | yes | Display title of the bookmarked entity. min length `1`, max length `255` |
| `type` | `business` \| `place` \| `property` \| `hotel` \| `restaurant` \| `conversation` \| `search` \| `other` | no | Category of the bookmarked entity. default `other` |
| `external_id` | string | yes | Identifier of the entity in the upstream provider. min length `1`, max length `255` |
| `item_metadata` | object | no | Provider payload kept alongside the bookmark. |

**Example request**

```json
{
  "title": "3 Bed Apartment in Gulberg",
  "type": "business",
  "external_id": "string",
  "item_metadata": {}
}
```

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `201` | [`FavoriteResponse`](#schema-favoriteresponse) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Validation Error |

**Example response** (`201`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
    "created_at": "2026-08-06T18:20:11.482Z",
    "updated_at": "2026-08-06T18:20:11.482Z",
    "user_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
    "title": "3 Bed Apartment in Gulberg",
    "type": "business",
    "external_id": "string",
    "metadata": {}
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `DELETE /api/v1/favorites`

**Remove favourites**

Authentication: Bearer token required

Deletes bookmarks in bulk.

Pass `type` and `external_id` to un-star one entity by its provider identifier — the path a client takes when the user taps a filled star and does not know the bookmark's own id. Pass neither to clear every bookmark the user holds.

**Query parameters**

| Name | Type | Required | Notes |
| --- | --- | --- | --- |
| `type` | `business` \| `place` \| `property` \| `hotel` \| `restaurant` \| `conversation` \| `search` \| `other` \| null | no | Restrict the listing to one category. |
| `external_id` | string \| null | no | Provider identifier to un-star. |

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`FavoriteDeletionResult`](#schema-favoritedeletionresult) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `404` | [`ErrorResponse`](#schema-errorresponse) | Not Found |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Validation Error |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "deleted": 1
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `GET /api/v1/favorites/categories`

**My favourite categories**

Authentication: Bearer token required

Returns how many bookmarks the signed-in user holds in each category, largest first, alongside the overall total. Categories with no bookmarks are omitted, so an empty account returns an empty list rather than a row of zeroes.

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`FavoriteStats`](#schema-favoritestats) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "total": 1,
    "categories": [
      {
        "type": "business",
        "label": "string",
        "count": 1
      }
    ]
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `GET /api/v1/favorites/{favorite_id}`

**Get one favourite**

Authentication: Bearer token required

Returns a single bookmark owned by the signed-in user. A bookmark belonging to someone else answers `404`, not `403`, so the endpoint cannot be used to probe for identifiers.

**Path parameters**

| Name | Type | Required | Notes |
| --- | --- | --- | --- |
| `favorite_id` | string (uuid) | yes | Favourite identifier. |

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`FavoriteResponse`](#schema-favoriteresponse) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `404` | [`ErrorResponse`](#schema-errorresponse) | Not Found |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Validation Error |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
    "created_at": "2026-08-06T18:20:11.482Z",
    "updated_at": "2026-08-06T18:20:11.482Z",
    "user_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
    "title": "3 Bed Apartment in Gulberg",
    "type": "business",
    "external_id": "string",
    "metadata": {}
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `PATCH /api/v1/favorites/{favorite_id}`

**Edit a favourite**

Authentication: Bearer token required

Updates a bookmark's display title or stored payload. Omitted fields are left untouched.

**Path parameters**

| Name | Type | Required | Notes |
| --- | --- | --- | --- |
| `favorite_id` | string (uuid) | yes | Favourite identifier. |

**Request body** (`application/json`, `UpdateFavoriteRequest`)

| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `title` | string \| null | no | — |
| `item_metadata` | object \| null | no | Provider payload kept alongside the bookmark. |

**Example request**

```json
{
  "title": "3 Bed Apartment in Gulberg",
  "item_metadata": {}
}
```

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`FavoriteResponse`](#schema-favoriteresponse) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `404` | [`ErrorResponse`](#schema-errorresponse) | Not Found |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Validation Error |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
    "created_at": "2026-08-06T18:20:11.482Z",
    "updated_at": "2026-08-06T18:20:11.482Z",
    "user_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
    "title": "3 Bed Apartment in Gulberg",
    "type": "business",
    "external_id": "string",
    "metadata": {}
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `DELETE /api/v1/favorites/{favorite_id}`

**Remove a favourite**

Authentication: Bearer token required

Deletes one bookmark. The bookmarked entity itself is untouched.

**Path parameters**

| Name | Type | Required | Notes |
| --- | --- | --- | --- |
| `favorite_id` | string (uuid) | yes | Favourite identifier. |

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | null | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `404` | [`ErrorResponse`](#schema-errorresponse) | Not Found |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Validation Error |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": null,
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

### Dashboard

One request answering what the signed-in user has been doing: chat and search activity, saved items, model usage and a recent activity feed.

#### `GET /api/v1/dashboard`

**My dashboard**

Authentication: Bearer token required

Everything the signed-in user's home screen needs, in one request:

- **Chats** — conversations owned, archived and pinned, and how many messages they hold.
- **Searches** — web and map searches recorded, how many were served from cache, and the split per search type.
- **Favourites** — bookmarks held, per category.
- **AI usage** — model tokens billed and the average per conversation.
- **Recent activity** — the latest conversations and searches merged into one feed, newest first.

Every figure is a count or a small ordered read; nothing here scans the user's whole history, so the response does not get slower the longer the account is used. The payload is cached briefly and is invalidated by the same writes that invalidate the conversation list.

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`DashboardSummary`](#schema-dashboardsummary) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "chats": {
      "total": 1,
      "archived": 1,
      "pinned": 1,
      "messages": 1,
      "messages_sent": 1
    },
    "searches": {
      "total": 1,
      "web": 1,
      "map": 1,
      "cached": 1,
      "cache_hit_rate": 1.0,
      "by_type": {}
    },
    "favorites": {
      "total": 1,
      "by_type": {}
    },
    "ai_usage": {
      "total_tokens": 1,
      "conversations": 1,
      "average_tokens_per_conversation": 1.0
    },
    "recent_activity": [
      {
        "kind": "conversation",
        "title": "3 Bed Apartment in Gulberg",
        "reference": "string",
        "occurred_at": "2026-08-06T18:20:11.482Z",
        "details": {}
      }
    ],
    "since": "2026-08-06T18:20:11.482Z",
    "generated_at": "2026-08-06T18:20:11.482Z"
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

### Properties

The property catalogue: browsing, filtered search and budget-aware recommendations across the cities Queryly covers, plus the photographs attached to a listing.

**On imagery.** A listing's pictures are uploaded against it, by whoever manages it, and are stored one row per photograph keyed to exactly one property — a photograph is never shared between two listings. `thumbnail` and `gallery` on every property response are derived from those rows: the primary image, and the rest in order. The catalogue ships with **no** photographs, so a listing answers `thumbnail: null` and `gallery: []` until real ones are uploaded. Nothing is generated or borrowed to fill the gap; render your own placeholder for that state.

#### `GET /api/v1/properties`

**Browse properties**

Authentication: Bearer token required

Returns the catalogue, newest first, with pagination metadata in `meta.pagination`.

Every filter is optional and they combine. `area` matches as a prefix, so `DHA` finds `DHA Phase 5`. Only available listings are returned unless `status` says otherwise.

`sort_by` accepts `created_at`, `price`, `area_sqft`, `bedrooms` and `city`.

This endpoint is **public** — a visitor can browse before signing up.

**Query parameters**

| Name | Type | Required | Notes |
| --- | --- | --- | --- |
| `q` | string \| null | no | Free-text term. |
| `city` | string \| null | no | City to search. |
| `area` | string \| null | no | Neighbourhood. |
| `property_type` | array of `apartment` \| `house` \| `villa` \| `plot` \| `office` \| `shop` \| `warehouse` \| null | no | Restrict to these kinds. |
| `listing_type` | `sale` \| `rent` \| null | no | Sale or rent listings. |
| `status` | `available` \| `reserved` \| `sold` \| `rented` \| `off_market` \| null | no | Availability; omit for available only. default `available` |
| `min_price` | number \| null | no | Lowest price. |
| `max_price` | number \| null | no | Highest price. |
| `min_bedrooms` | integer \| null | no | Fewest bedrooms. |
| `max_bedrooms` | integer \| null | no | Most bedrooms. |
| `page` | integer | no | 1-based page number. min `1`, default `1` |
| `page_size` | integer | no | Number of items per page. min `1`, max `100`, default `20` |
| `sort_by` | string \| null | no | Field name to sort by. |
| `sort_order` | `asc` \| `desc` | no | Sort direction. default `asc` |

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | array of [`PropertySummary`](#schema-propertysummary) | Successful Response |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Validation Error |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": [
    {
      "id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
      "title": "3 Bed Apartment in Gulberg",
      "city": "Lahore",
      "area": "Gulberg III, Lahore",
      "property_type": "apartment",
      "listing_type": "sale",
      "status": "available",
      "price": "string",
      "currency": "PKR",
      "bedrooms": 1,
      "bathrooms": 1,
      "area_sqft": 1,
      "thumbnail": "https://queryly.pk/example"
    }
  ],
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `GET /api/v1/properties/facets`

**Filter options**

Authentication: public

Returns the values the catalogue can actually be filtered by — the cities and neighbourhoods holding listings, the property and listing types, and the price range.

Build filter controls from this rather than from a hard-coded list, which drifts as the catalogue changes.

**Query parameters**

| Name | Type | Required | Notes |
| --- | --- | --- | --- |
| `city` | string \| null | no | Narrow areas to one city. |

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`PropertyFacets`](#schema-propertyfacets) | Successful Response |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Validation Error |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "cities": [
      "string"
    ],
    "areas": [
      "string"
    ],
    "property_types": [
      "string"
    ],
    "listing_types": [
      "string"
    ],
    "min_price": "string",
    "max_price": "string",
    "counts_by_city": {}
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `POST /api/v1/properties/search`

**Search properties**

Authentication: Bearer token required

The same search as `GET /properties`, taking the criteria in a body instead of the query string. Use this when the filter set is large enough to be awkward as query parameters — several property types plus price and room ranges.

Contradictory ranges are rejected with a 422 rather than silently returning nothing: `min_price` above `max_price` is a bug in the caller, not an empty result.

**Query parameters**

| Name | Type | Required | Notes |
| --- | --- | --- | --- |
| `page` | integer | no | 1-based page number. min `1`, default `1` |
| `page_size` | integer | no | Number of items per page. min `1`, max `100`, default `20` |
| `sort_by` | string \| null | no | Field name to sort by. |
| `sort_order` | `asc` \| `desc` | no | Sort direction. default `asc` |

**Request body** (`application/json`, `PropertyFilters`)

| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `query` | string \| null | no | Free-text term. |
| `city` | string \| null | no | City to search in. |
| `area` | string \| null | no | Neighbourhood, matched as a prefix. |
| `property_types` | array of `apartment` \| `house` \| `villa` \| `plot` \| `office` \| `shop` \| `warehouse` \| null | no | Restrict to these physical kinds. |
| `listing_type` | `sale` \| `rent` \| null | no | Restrict to sale or rent listings. |
| `status` | `available` \| `reserved` \| `sold` \| `rented` \| `off_market` \| null | no | Availability to filter on. Send `null` to include every state. default `available` |
| `min_price` | number \| string \| null | no | Lowest acceptable price. |
| `max_price` | number \| string \| null | no | Highest acceptable price. |
| `min_bedrooms` | integer \| null | no | Fewest acceptable bedrooms. |
| `max_bedrooms` | integer \| null | no | Most acceptable bedrooms. |
| `min_bathrooms` | integer \| null | no | Fewest acceptable bathrooms. |
| `min_area_sqft` | integer \| null | no | Smallest covered area. |
| `max_area_sqft` | integer \| null | no | Largest covered area. |

**Example request**

```json
{
  "city": "Lahore",
  "listing_type": "sale",
  "max_price": "25000000",
  "min_bedrooms": 3,
  "property_types": [
    "apartment",
    "house"
  ]
}
```

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | array of [`PropertySummary`](#schema-propertysummary) | Successful Response |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Unprocessable Content |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": [
    {
      "id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
      "title": "3 Bed Apartment in Gulberg",
      "city": "Lahore",
      "area": "Gulberg III, Lahore",
      "property_type": "apartment",
      "listing_type": "sale",
      "status": "available",
      "price": "string",
      "currency": "PKR",
      "bedrooms": 1,
      "bathrooms": 1,
      "area_sqft": 1,
      "thumbnail": "https://queryly.pk/example"
    }
  ],
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `POST /api/v1/properties/recommend`

**Recommend properties**

Authentication: Bearer token required

Ranks the catalogue against what a customer wants and returns the best matches with the reasons behind each.

Preferences may be given **structurally** (`city`, `budget`, `bedrooms`) or as free text in `message` — *"I need a 3 bed flat in Lahore, budget around 2.5 crore"* — which is read for a city, a budget in local units (lac, crore, k, million), a room count and a property type. Both may be combined; explicit fields win.

Constraints are **scored, not filtered**. A listing slightly over budget still appears, ranked lower, because a customer quoting a round number means approximately. Each result carries `score` from 0 to 1 and `reasons` explaining the placing.

**Request body** (`application/json`, `RecommendationRequest`)

| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `message` | string \| null | no | What the customer said, in their own words. Preferences are read out of it and merged with any given explicitly below. |
| `city` | string \| null | no | Preferred city. |
| `areas` | array of string \| null | no | Preferred neighbourhoods. |
| `budget` | number \| string \| null | no | What they can spend. |
| `listing_type` | `sale` \| `rent` \| null | no | Whether they are buying or renting. |
| `property_types` | array of `apartment` \| `house` \| `villa` \| `plot` \| `office` \| `shop` \| `warehouse` \| null | no | Kinds they are interested in. |
| `bedrooms` | integer \| null | no | Bedrooms wanted. |
| `bathrooms` | integer \| null | no | Bathrooms wanted. |
| `limit` | integer | no | Largest number of recommendations to return. min `1.0`, max `25.0`, default `5` |

**Example request**

```json
{
  "areas": [
    "DHA Phase 2"
  ],
  "bedrooms": 3,
  "budget": "15000000",
  "city": "Islamabad",
  "limit": 5,
  "listing_type": "sale"
}
```

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | array of [`PropertyRecommendation`](#schema-propertyrecommendation) | Successful Response |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Unprocessable Content |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": [
    {
      "property": {
        "id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
        "title": "3 Bed Apartment in Gulberg",
        "city": "Lahore",
        "area": "Gulberg III, Lahore",
        "property_type": "apartment",
        "listing_type": "sale",
        "status": "available",
        "price": "string",
        "currency": "PKR",
        "bedrooms": 1,
        "bathrooms": 1,
        "area_sqft": 1,
        "thumbnail": "https://queryly.pk/example"
      },
      "score": 1.0,
      "reasons": [
        "string"
      ]
    }
  ],
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `GET /api/v1/properties/{property_id}`

**Get a property**

Authentication: Bearer token required

Returns one listing in full: description, address, coordinates, the image gallery, amenity flags, nearby landmarks and the listing agent's contact details.

`amenities` is an open map of flags — `gas`, `electricity`, `internet`, `lift`, `security`, `lawn`, `parking` and others depending on the property kind.

**Imagery.** `thumbnail` is the listing's primary photograph and `gallery` holds the rest, in order. Both are **derived** from the listing's uploaded images rather than stored beside them, so they cannot drift out of step with what is actually in the store. A listing that has no photographs yet answers `thumbnail: null` and `gallery: []` — render your own placeholder for that case; the API does not invent one. `images` carries the same photographs with their identifiers, which is what you need to reorder or delete one. See [`POST /properties/{property_id}/images`](#post-apiv1propertiespropertyidimages).

**Path parameters**

| Name | Type | Required | Notes |
| --- | --- | --- | --- |
| `property_id` | string (uuid) | yes | Property identifier. |

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`PropertyResponse`](#schema-propertyresponse) | Successful Response |
| `404` | [`ErrorResponse`](#schema-errorresponse) | Not Found |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Validation Error |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "area": "F-11",
    "area_sqft": 1850,
    "bathrooms": 2,
    "bedrooms": 3,
    "city": "Islamabad",
    "currency": "PKR",
    "id": "6f1a...",
    "listing_type": "sale",
    "price": "42500000.00",
    "property_type": "apartment",
    "status": "available",
    "title": "3 Bedroom Apartment in F-11",
    "thumbnail": "/media/properties/6f1a2b3c-4d5e-6f70-8192-a3b4c5d6e7f8/primary/9c3d8b7a.jpg",
    "gallery": [
      "/media/properties/6f1a2b3c-4d5e-6f70-8192-a3b4c5d6e7f8/gallery/1a2b3c4d.jpg",
      "/media/properties/6f1a2b3c-4d5e-6f70-8192-a3b4c5d6e7f8/gallery/5e6f7a8b.jpg"
    ],
    "images": [
      {
        "id": "1b9d6bcd-bbfd-4b2d-9b5d-ab8dfbbd4bed",
        "property_id": "6f1a2b3c-4d5e-6f70-8192-a3b4c5d6e7f8",
        "url": "/media/properties/6f1a2b3c-4d5e-6f70-8192-a3b4c5d6e7f8/primary/9c3d8b7a.jpg",
        "storage_key": "properties/6f1a2b3c-4d5e-6f70-8192-a3b4c5d6e7f8/primary/9c3d8b7a.jpg",
        "is_primary": true,
        "sort_order": 0,
        "content_type": "image/jpeg",
        "size_bytes": 284913
      }
    ]
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

A listing with no photographs yet:

```json
{
  "success": true,
  "message": "Property retrieved.",
  "data": {
    "id": "6f1a...",
    "title": "3 Bedroom Apartment in F-11",
    "thumbnail": null,
    "gallery": [],
    "images": []
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `GET /api/v1/properties/{property_id}/images`

**List a property's images**

Authentication: none — public, like the rest of the catalogue

Returns every photograph attached to a listing, the lead image first and the gallery after it in `sort_order`.

This is the same set `GET /properties/{property_id}` returns as `thumbnail` and `gallery`, but carrying each image's identifier — which is what you need to reorder or delete one.

A listing with no photographs answers `200` with an empty list, not a `404`.

**Path parameters**

| Name | Type | Required | Notes |
| --- | --- | --- | --- |
| `property_id` | string (uuid) | yes | Property identifier. |

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | array of [`PropertyImageResponse`](#schema-propertyimageresponse) | Successful Response |
| `404` | [`ErrorResponse`](#schema-errorresponse) | Property not found |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Validation Error |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Property images retrieved.",
  "data": [
    {
      "id": "1b9d6bcd-bbfd-4b2d-9b5d-ab8dfbbd4bed",
      "property_id": "6f1a2b3c-4d5e-6f70-8192-a3b4c5d6e7f8",
      "url": "/media/properties/6f1a2b3c-4d5e-6f70-8192-a3b4c5d6e7f8/primary/9c3d8b7a.jpg",
      "storage_key": "properties/6f1a2b3c-4d5e-6f70-8192-a3b4c5d6e7f8/primary/9c3d8b7a.jpg",
      "is_primary": true,
      "sort_order": 0,
      "content_type": "image/jpeg",
      "size_bytes": 284913,
      "original_filename": "living-room.jpg",
      "alt_text": "Living room looking onto the terrace",
      "created_at": "2026-08-11T09:15:00Z",
      "updated_at": "2026-08-11T09:15:00Z"
    }
  ],
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `POST /api/v1/properties/{property_id}/images`

**Upload a property image**

Authentication: Bearer token required

Attaches a photograph to a listing and returns it, URL included. Sent as `multipart/form-data`.

**Accepted formats:** `image/jpeg`, `image/png`, `image/webp`. **Maximum size:** 10 MB.

**The format is read from the file's bytes**, never from the `Content-Type` you send or the filename's extension — both are trivially forged. A script renamed `kitchen.jpg` and served as `image/jpeg` is rejected with a `422` whatever it claims to be. The stored path is generated server-side from a UUID, so your filename never reaches the filesystem; it comes back as `original_filename` for display and is otherwise ignored.

**Authorisation.** You must manage the listing — be the account named in its `owner_user_id` — or hold platform privileges. A seeded catalogue listing nobody has claimed has no owner, so only an administrator can add to it; anyone else gets a `403`.

Send `is_primary=true` to make this the lead image, which demotes whichever held the slot to the gallery rather than deleting it. **The first photograph uploaded always becomes the primary**, whatever you ask for: a listing whose only picture sat in the gallery would render the no-photograph fallback while plainly having one.

A listing holds at most 30 photographs; the one past that answers `409`.

**Storage layout.** Files are filed under the listing that owns them, and the folder records the image's role:

```
properties/{property_id}/primary/{uuid}.jpg
properties/{property_id}/gallery/{uuid}.jpg
```

Served from `GET /media/{storage_key}` — the `url` field is that path, ready to use.

**Path parameters**

| Name | Type | Required | Notes |
| --- | --- | --- | --- |
| `property_id` | string (uuid) | yes | Property identifier. |

**Form fields** (`multipart/form-data`)

| Name | Type | Required | Notes |
| --- | --- | --- | --- |
| `file` | binary | yes | The photograph to store. |
| `is_primary` | boolean | no | Make this the listing's lead image. default `false` |
| `alt_text` | string | no | What the photograph shows. max length `255` |

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `201` | [`PropertyImageResponse`](#schema-propertyimageresponse) | Image stored |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Not authenticated |
| `403` | [`ErrorResponse`](#schema-errorresponse) | You do not manage this property |
| `404` | [`ErrorResponse`](#schema-errorresponse) | Property not found |
| `409` | [`ErrorResponse`](#schema-errorresponse) | Image limit reached |
| `413` | [`ErrorResponse`](#schema-errorresponse) | File too large |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Not a supported image |

**Example request**

```bash
curl -X POST https://api.queryly.dev/api/v1/properties/6f1a.../images \
  -H "Authorization: Bearer $ACCESS_TOKEN" \
  -F "file=@living-room.jpg" \
  -F "is_primary=true" \
  -F "alt_text=Living room looking onto the terrace"
```

**Example response** (`201`)

```json
{
  "success": true,
  "message": "Property image uploaded.",
  "data": {
    "id": "1b9d6bcd-bbfd-4b2d-9b5d-ab8dfbbd4bed",
    "property_id": "6f1a2b3c-4d5e-6f70-8192-a3b4c5d6e7f8",
    "url": "/media/properties/6f1a2b3c-4d5e-6f70-8192-a3b4c5d6e7f8/primary/9c3d8b7a.jpg",
    "storage_key": "properties/6f1a2b3c-4d5e-6f70-8192-a3b4c5d6e7f8/primary/9c3d8b7a.jpg",
    "is_primary": true,
    "sort_order": 0,
    "content_type": "image/jpeg",
    "size_bytes": 284913,
    "original_filename": "living-room.jpg",
    "alt_text": "Living room looking onto the terrace",
    "created_at": "2026-08-11T09:15:00Z",
    "updated_at": "2026-08-11T09:15:00Z"
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

**Example error** (`422` — the bytes are not an image)

```json
{
  "success": false,
  "message": "This file type is not supported here.",
  "data": null,
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
    "error": {
      "code": "unsupported_file_type",
      "message": "This file type is not supported here.",
      "details": {
        "allowed_types": ["image/jpeg", "image/png", "image/webp"],
        "detected_type": null
      }
    }
  }
}
```

#### `PATCH /api/v1/properties/{property_id}/images/{image_id}`

**Update a property image**

Authentication: Bearer token required

Changes a photograph's role, its position in the gallery, or its description. Send only the fields you are changing; an empty body is a `422`.

`is_primary: true` promotes it to the lead image and demotes the previous one to the gallery. **The file is relocated to match** — a promoted image moves from `gallery/` to `primary/` — so the storage layout never contradicts the database. Its `storage_key` and `url` therefore change; read the new ones off the response.

Same authorisation as uploading: the listing's manager, or an administrator. An image filed under a **different** listing answers `404` rather than `403`, so this cannot be used to discover which identifiers are real.

**Path parameters**

| Name | Type | Required | Notes |
| --- | --- | --- | --- |
| `property_id` | string (uuid) | yes | Property identifier. |
| `image_id` | string (uuid) | yes | Property-image identifier. |

**Request body**

[`PropertyImageUpdate`](#schema-propertyimageupdate)

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`PropertyImageResponse`](#schema-propertyimageresponse) | Image updated |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Not authenticated |
| `403` | [`ErrorResponse`](#schema-errorresponse) | You do not manage this property |
| `404` | [`ErrorResponse`](#schema-errorresponse) | Property or image not found |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Validation Error |

**Example request**

```json
{
  "is_primary": true
}
```

#### `DELETE /api/v1/properties/{property_id}/images/{image_id}`

**Delete a property image**

Authentication: Bearer token required

Removes a photograph from a listing and deletes the stored file.

The row goes first and the file second: an orphaned file is a housekeeping problem, an orphaned row is a listing rendering a broken image.

**Deleting the lead image promotes the next one** in the gallery — relocated as well as re-flagged — so a listing that still holds photographs does not fall back to showing none. Remove the last one and `thumbnail` becomes `null` and `gallery` empty, which is the honest answer.

Same authorisation as uploading: the listing's manager, or an administrator. An image belonging to another listing answers `404`.

**Path parameters**

| Name | Type | Required | Notes |
| --- | --- | --- | --- |
| `property_id` | string (uuid) | yes | Property identifier. |
| `image_id` | string (uuid) | yes | Property-image identifier. |

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`ClearedResponse`](#schema-clearedresponse) | Image deleted |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Not authenticated |
| `403` | [`ErrorResponse`](#schema-errorresponse) | You do not manage this property |
| `404` | [`ErrorResponse`](#schema-errorresponse) | Property or image not found |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Validation Error |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Property image deleted.",
  "data": {
    "deleted": 1
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `GET /media/{storage_key}`

**Fetch a stored file**

Authentication: none

Serves an uploaded file straight from the media store — a property photograph, an avatar, a chat attachment. This is **not** under `/api/v1`: it is a static mount, and the path is exactly the `storage_key` the upload returned.

```
GET /media/properties/6f1a2b3c-.../primary/9c3d8b7a.jpg
```

Answers `404` for a key that does not exist, including one that has been deleted. A key that tries to climb out of the media root is refused rather than resolved.

Under a different storage backend — S3, Cloudinary — the `url` field points at that provider instead and this mount is unused; that is why a client should render `url` as given rather than composing it from `storage_key` itself.

#### `POST /api/v1/properties/{property_id}/contact`

**Ask about a property**

Authentication: Bearer token required

Passes a question about a listing to whoever is selling it.

**Neither side learns the other's address.** The message is sent by Queryly with a reply-to of the contact the enquirer supplied, so the owner can answer without the enquirer's address being published to them by us, and the owner's own address is never returned to the enquirer. `reply_to` echoes back where the reply has been directed so a client can show it.

`contact_email` defaults to the signed-in account's address. Supply one to be replied to elsewhere.

Answers `202`, not `201`: nothing is created, and the message is handed to a background task, so a response means the enquiry was accepted rather than that it has landed. A listing with no contact on file answers `400` and suggests raising a support ticket.

**Path parameters**

| Name | Type | Required | Notes |
| --- | --- | --- | --- |
| `property_id` | string (uuid) | yes | Property identifier. |

**Request body** (`application/json`, `PropertyEnquiryRequest`)

| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `message` | string | yes | The enquiry itself. min length `10`, max length `5000` |
| `contact_email` | string (email) \| null | no | Where the reply should go. Defaults to the signed-in account's address; supply one to be replied to somewhere else. |
| `name` | string \| null | no | Name to introduce the sender by. |

**Example request**

```json
{
  "contact_email": "buyer@example.com",
  "message": "Is the DHA Phase 6 house still available for viewing this weekend?",
  "name": "Ayesha Khan"
}
```

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `202` | [`EnquirySent`](#schema-enquirysent) | Successful Response |
| `400` | [`ErrorResponse`](#schema-errorresponse) | Bad Request |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `404` | [`ErrorResponse`](#schema-errorresponse) | Not Found |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Validation Error |

**Example response** (`202`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "property_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
    "reply_to": "string",
    "detail": "string"
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

### Property Visits

Scheduling, rescheduling and cancelling a viewing. A property holds one open visit per user at a time, so a double booking is rejected rather than silently duplicated.

#### `GET /api/v1/visits`

**List my visits**

Authentication: Bearer token required

Returns the signed-in user's viewings, soonest first, with pagination metadata in `meta.pagination`. Each entry carries a summary of the property, so a list can be rendered without a second call.

Pass `upcoming=true` for only the viewings still ahead, or `status` to filter on one lifecycle state.

**Query parameters**

| Name | Type | Required | Notes |
| --- | --- | --- | --- |
| `status` | `scheduled` \| `confirmed` \| `rescheduled` \| `completed` \| `cancelled` \| `no_show` \| null | no | Lifecycle state. |
| `upcoming` | boolean | no | Only viewings still ahead. default `False` |
| `page` | integer | no | 1-based page number. min `1`, default `1` |
| `page_size` | integer | no | Number of items per page. min `1`, max `100`, default `20` |
| `sort_by` | string \| null | no | Field name to sort by. |
| `sort_order` | `asc` \| `desc` | no | Sort direction. default `asc` |

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | array of [`VisitResponse`](#schema-visitresponse) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Validation Error |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": [
    {
      "id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
      "created_at": "2026-08-06T18:20:11.482Z",
      "updated_at": "2026-08-06T18:20:11.482Z",
      "property_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
      "property": {
        "id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
        "title": "3 Bed Apartment in Gulberg",
        "city": "Lahore",
        "area": "Gulberg III, Lahore",
        "property_type": "apartment",
        "listing_type": "sale",
        "status": "available",
        "price": "string",
        "currency": "PKR",
        "bedrooms": 1,
        "bathrooms": 1,
        "area_sqft": 1,
        "thumbnail": "https://queryly.pk/example"
      },
      "visit_date": "2026-08-06",
      "visit_time": "string",
      "status": "scheduled",
      "notes": "string",
      "cancellation_reason": "string",
      "cancelled_at": "2026-08-06T18:20:11.482Z"
    }
  ],
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `POST /api/v1/visits`

**Book a visit**

Authentication: Bearer token required

Books a viewing of a property for the signed-in user.

**Rules enforced:**

- The property must still be available; a sold or let listing is rejected with a 409.
- The slot must fall between 10:00 and 18:00, any day of the week.
- At least two hours' notice, and no more than 90 days ahead.
- One open viewing per property per customer. Asking for a second returns a 409 carrying the existing `visit_id` in `meta.error.details` — reschedule that one instead.

**Request body** (`application/json`, `VisitCreate`)

| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `property_id` | string (uuid) | yes | Property to view. |
| `visit_date` | string (date) | yes | Local date of the viewing. |
| `visit_time` | string (time) | yes | Local start time, e.g. `15:30`. |
| `notes` | string \| null | no | Anything to pass on. |

**Example request**

```json
{
  "notes": "Please call when you arrive.",
  "property_id": "6f1a2b3c-4d5e-6f70-8192-a3b4c5d6e7f8",
  "visit_date": "2026-08-20",
  "visit_time": "15:30"
}
```

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `201` | [`VisitResponse`](#schema-visitresponse) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `404` | [`ErrorResponse`](#schema-errorresponse) | Not Found |
| `409` | [`ErrorResponse`](#schema-errorresponse) | Conflict |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Unprocessable Content |

**Example response** (`201`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
    "created_at": "2026-08-06T18:20:11.482Z",
    "updated_at": "2026-08-06T18:20:11.482Z",
    "property_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
    "property": {
      "id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
      "title": "3 Bed Apartment in Gulberg",
      "city": "Lahore",
      "area": "Gulberg III, Lahore",
      "property_type": "apartment",
      "listing_type": "sale",
      "status": "available",
      "price": "string",
      "currency": "PKR",
      "bedrooms": 1,
      "bathrooms": 1,
      "area_sqft": 1,
      "thumbnail": "https://queryly.pk/example"
    },
    "visit_date": "2026-08-06",
    "visit_time": "string",
    "status": "scheduled",
    "notes": "string",
    "cancellation_reason": "string",
    "cancelled_at": "2026-08-06T18:20:11.482Z"
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `GET /api/v1/visits/{visit_id}`

**Get a visit**

Authentication: Bearer token required

Returns one of the signed-in user's viewings, with the property it is for.

A viewing belonging to another account answers 404, not 403: a 403 would confirm the identifier is real.

**Path parameters**

| Name | Type | Required | Notes |
| --- | --- | --- | --- |
| `visit_id` | string (uuid) | yes | Visit identifier. |

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`VisitResponse`](#schema-visitresponse) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `404` | [`ErrorResponse`](#schema-errorresponse) | Not Found |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Validation Error |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
    "created_at": "2026-08-06T18:20:11.482Z",
    "updated_at": "2026-08-06T18:20:11.482Z",
    "property_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
    "property": {
      "id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
      "title": "3 Bed Apartment in Gulberg",
      "city": "Lahore",
      "area": "Gulberg III, Lahore",
      "property_type": "apartment",
      "listing_type": "sale",
      "status": "available",
      "price": "string",
      "currency": "PKR",
      "bedrooms": 1,
      "bathrooms": 1,
      "area_sqft": 1,
      "thumbnail": "https://queryly.pk/example"
    },
    "visit_date": "2026-08-06",
    "visit_time": "string",
    "status": "scheduled",
    "notes": "string",
    "cancellation_reason": "string",
    "cancelled_at": "2026-08-06T18:20:11.482Z"
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `PATCH /api/v1/visits/{visit_id}`

**Reschedule a visit**

Authentication: Bearer token required

Moves a viewing to a new slot. The new slot is validated exactly as a new booking is.

Only an open viewing can be moved — one already completed or cancelled is rejected with a 422.

**Path parameters**

| Name | Type | Required | Notes |
| --- | --- | --- | --- |
| `visit_id` | string (uuid) | yes | Visit identifier. |

**Request body** (`application/json`, `VisitUpdate`)

| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `visit_date` | string (date) | yes | New local date. |
| `visit_time` | string (time) | yes | New local start time. |
| `notes` | string \| null | no | Replacement notes. |

**Example request**

```json
{
  "visit_date": "2026-08-22",
  "visit_time": "11:00"
}
```

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`VisitResponse`](#schema-visitresponse) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `404` | [`ErrorResponse`](#schema-errorresponse) | Not Found |
| `409` | [`ErrorResponse`](#schema-errorresponse) | Conflict |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Unprocessable Content |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
    "created_at": "2026-08-06T18:20:11.482Z",
    "updated_at": "2026-08-06T18:20:11.482Z",
    "property_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
    "property": {
      "id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
      "title": "3 Bed Apartment in Gulberg",
      "city": "Lahore",
      "area": "Gulberg III, Lahore",
      "property_type": "apartment",
      "listing_type": "sale",
      "status": "available",
      "price": "string",
      "currency": "PKR",
      "bedrooms": 1,
      "bathrooms": 1,
      "area_sqft": 1,
      "thumbnail": "https://queryly.pk/example"
    },
    "visit_date": "2026-08-06",
    "visit_time": "string",
    "status": "scheduled",
    "notes": "string",
    "cancellation_reason": "string",
    "cancelled_at": "2026-08-06T18:20:11.482Z"
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `DELETE /api/v1/visits/{visit_id}`

**Cancel a visit**

Authentication: Bearer token required

Cancels a viewing, recording the reason when one is given. Free of charge, at any time.

The viewing is **kept** with a `cancelled` status rather than deleted, so the history stays honest. Cancelling one that is already cancelled succeeds without changing the original reason.

**Path parameters**

| Name | Type | Required | Notes |
| --- | --- | --- | --- |
| `visit_id` | string (uuid) | yes | Visit identifier. |

**Request body** (`application/json`)

**Example request**

```json
{
  "reason": "string"
}
```

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`VisitResponse`](#schema-visitresponse) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `404` | [`ErrorResponse`](#schema-errorresponse) | Not Found |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Validation Error |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
    "created_at": "2026-08-06T18:20:11.482Z",
    "updated_at": "2026-08-06T18:20:11.482Z",
    "property_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
    "property": {
      "id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
      "title": "3 Bed Apartment in Gulberg",
      "city": "Lahore",
      "area": "Gulberg III, Lahore",
      "property_type": "apartment",
      "listing_type": "sale",
      "status": "available",
      "price": "string",
      "currency": "PKR",
      "bedrooms": 1,
      "bathrooms": 1,
      "area_sqft": 1,
      "thumbnail": "https://queryly.pk/example"
    },
    "visit_date": "2026-08-06",
    "visit_time": "string",
    "status": "scheduled",
    "notes": "string",
    "cancellation_reason": "string",
    "cancelled_at": "2026-08-06T18:20:11.482Z"
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

### Customer Support

Customer support: tickets, complaints, refund requests, escalation to a human agent, and the answered-questions library the assistant draws on.

#### `GET /api/v1/support/faqs`

**List answered questions**

Authentication: public

Returns the answered-questions library. Answers are **Markdown** and may contain headings, lists and tables.

`q` searches questions, keywords and bodies, best match first. `category` narrows to one grouping — call `/support/faqs/categories` for the list.

These are the same answers the AI assistant quotes, so a help centre built on this endpoint can never contradict the assistant.

This endpoint is **public**.

**Query parameters**

| Name | Type | Required | Notes |
| --- | --- | --- | --- |
| `q` | string \| null | no | Free-text term. |
| `category` | string \| null | no | Restrict to one category. |
| `limit` | integer \| null | no | Maximum entries. |

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | array of [`FaqResponse`](#schema-faqresponse) | Successful Response |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Validation Error |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": [
    {
      "id": "string",
      "category": "string",
      "question": "string",
      "answer": "string"
    }
  ],
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `GET /api/v1/support/faqs/categories`

**List FAQ categories**

Authentication: public

Returns the categories the answered-questions library is grouped into.

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | array of string | Successful Response |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": [
    "string"
  ],
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `GET /api/v1/support/tickets`

**List my tickets**

Authentication: Bearer token required

Returns the signed-in user's tickets, newest first, with pagination metadata in `meta.pagination`.

Filter by `status` or `category`, or pass `q` to match the reference, subject and body.

**Query parameters**

| Name | Type | Required | Notes |
| --- | --- | --- | --- |
| `status` | `open` \| `pending` \| `resolved` \| `closed` \| null | no | Lifecycle state. |
| `category` | `booking_issue` \| `payment_issue` \| `property_issue` \| `refund` \| `complaint` \| `technical_issue` \| `other` \| null | no | Subject area. |
| `q` | string \| null | no | Free-text term. |
| `page` | integer | no | 1-based page number. min `1`, default `1` |
| `page_size` | integer | no | Number of items per page. min `1`, max `100`, default `20` |
| `sort_by` | string \| null | no | Field name to sort by. |
| `sort_order` | `asc` \| `desc` | no | Sort direction. default `asc` |

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | array of [`TicketResponse`](#schema-ticketresponse) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Validation Error |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": [
    {
      "id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
      "created_at": "2026-08-06T18:20:11.482Z",
      "updated_at": "2026-08-06T18:20:11.482Z",
      "ticket_number": "string",
      "category": "booking_issue",
      "priority": "low",
      "status": "open",
      "subject": "3 Bed Apartment in Gulberg",
      "description": "Is this still available?",
      "assigned_to": "string",
      "escalated": true,
      "resolved_at": "2026-08-06T18:20:11.482Z"
    }
  ],
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `POST /api/v1/support/tickets`

**Raise a support ticket**

Authentication: Bearer token required

Opens a ticket against the signed-in user's account and returns it with a `ticket_number` — a short reference such as `QRY-8F3A21` that a customer can quote.

Omit `priority` and it is derived from the category: a payment or refund problem opens at `high`, everything else at `normal`. A customer should not have to know to raise the priority on something that is costing them money.

**Two emails go out**, both on background tasks so neither delays this response:

| To | Subject | Carries |
| --- | --- | --- |
| The address on the account | `Your Queryly support ticket has been received` | Ticket ID, subject, category, status, creation time, and the message echoed back. Nothing internal — no priority, no queue. |
| `SUPPORT_EMAIL` | `New Queryly Support Ticket — {ticket_number}` | All of the above plus priority, the customer's name and their registered address. `Reply-To` is set to the customer, so an agent replying from their own client answers them rather than the support inbox. |

Each is dispatched **at most once per ticket**: the delivery log is checked for that ticket before either is sent, so a retried request cannot produce a second copy. A `201` means both were queued, not that either has landed — outcomes are readable at `GET /admin/emails`.

**Request body** (`application/json`, `TicketCreate`)

| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `category` | `booking_issue` \| `payment_issue` \| `property_issue` \| `refund` \| `complaint` \| `technical_issue` \| `other` | yes | Subject area of the ticket. |
| `subject` | string | yes | One-line summary. min length `3`, max length `255` |
| `description` | string | yes | Full description of the problem. min length `10`, max length `5000` |
| `priority` | `low` \| `normal` \| `high` \| `urgent` \| null | no | Explicit priority. Omit to let the category decide, which raises payment and refund tickets above normal automatically. |

**Example request**

```json
{
  "category": "payment_issue",
  "description": "I transferred the token on Monday and the booking still shows as unpaid. Reference TRX-4471.",
  "subject": "Token payment not showing against my booking"
}
```

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `201` | [`TicketResponse`](#schema-ticketresponse) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Validation Error |

**Example response** (`201`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
    "created_at": "2026-08-06T18:20:11.482Z",
    "updated_at": "2026-08-06T18:20:11.482Z",
    "ticket_number": "string",
    "category": "booking_issue",
    "priority": "low",
    "status": "open",
    "subject": "3 Bed Apartment in Gulberg",
    "description": "Is this still available?",
    "assigned_to": "string",
    "escalated": true,
    "resolved_at": "2026-08-06T18:20:11.482Z"
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `GET /api/v1/support/tickets/{ticket_id}`

**Get a ticket**

Authentication: Bearer token required

Returns one of the signed-in user's tickets.

A ticket belonging to another account answers 404, not 403 — a 403 would confirm the identifier is real and let someone enumerate other customers' tickets.

**Path parameters**

| Name | Type | Required | Notes |
| --- | --- | --- | --- |
| `ticket_id` | string (uuid) | yes | Ticket identifier. |

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`TicketResponse`](#schema-ticketresponse) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `404` | [`ErrorResponse`](#schema-errorresponse) | Not Found |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Validation Error |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
    "created_at": "2026-08-06T18:20:11.482Z",
    "updated_at": "2026-08-06T18:20:11.482Z",
    "ticket_number": "string",
    "category": "booking_issue",
    "priority": "low",
    "status": "open",
    "subject": "3 Bed Apartment in Gulberg",
    "description": "Is this still available?",
    "assigned_to": "string",
    "escalated": true,
    "resolved_at": "2026-08-06T18:20:11.482Z"
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `GET /api/v1/support/tickets/{ticket_id}/replies`

**List a ticket's replies**

Authentication: Bearer token required

Returns the conversation on a ticket, oldest first.

**Internal notes are excluded for customers.** They are filtered in the database query rather than after it, so a serialisation mistake cannot leak an agent's private note to the person it is about. Support staff see the full thread, notes included.

A ticket belonging to another account answers 404, not 403.

**Path parameters**

| Name | Type | Required | Notes |
| --- | --- | --- | --- |
| `ticket_id` | string (uuid) | yes | Ticket identifier. |

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | array of [`TicketReplyResponse`](#schema-ticketreplyresponse) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `404` | [`ErrorResponse`](#schema-errorresponse) | Not Found |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Validation Error |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": [
    {
      "id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
      "created_at": "2026-08-06T18:20:11.482Z",
      "updated_at": "2026-08-06T18:20:11.482Z",
      "ticket_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
      "author_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
      "body": "Is this still available?",
      "is_staff_reply": true,
      "is_internal": true
    }
  ],
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `POST /api/v1/support/tickets/{ticket_id}/replies`

**Reply to a ticket**

Authentication: Bearer token required

Adds a message to a ticket.

The reply moves the ticket: a staff reply sets it to `pending` — waiting on the customer — and a customer reply sets it back to `open`, because they have said something nobody has answered yet. A ticket that is already `resolved` or `closed` answers `409`; raise a new one and quote the old reference.

Set `is_internal` to leave an agent-only note. It is never shown to the customer and never emailed. Only support staff may set it — a customer who does is refused with `400` rather than having the flag quietly ignored, which would look identical to a note that worked.

**A staff reply emails the customer.** A customer's own reply does not email them back.

**Path parameters**

| Name | Type | Required | Notes |
| --- | --- | --- | --- |
| `ticket_id` | string (uuid) | yes | Ticket identifier. |

**Request body** (`application/json`, `TicketReplyCreate`)

| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `body` | string | yes | What to say. min length `1`, max length `5000` |
| `is_internal` | boolean | no | Mark the reply as an agent-only note, never shown to the customer and never emailed. Only support staff may set this; a customer who does is refused rather than having it quietly ignored. default `False` |

**Example request**

```json
{
  "body": "I have attached the bank receipt for the token payment.",
  "is_internal": false
}
```

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `201` | [`TicketReplyResponse`](#schema-ticketreplyresponse) | Successful Response |
| `400` | [`ErrorResponse`](#schema-errorresponse) | Bad Request |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `404` | [`ErrorResponse`](#schema-errorresponse) | Not Found |
| `409` | [`ErrorResponse`](#schema-errorresponse) | Conflict |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Validation Error |

**Example response** (`201`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
    "created_at": "2026-08-06T18:20:11.482Z",
    "updated_at": "2026-08-06T18:20:11.482Z",
    "ticket_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
    "author_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
    "body": "Is this still available?",
    "is_staff_reply": true,
    "is_internal": true
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `GET /api/v1/support/complaints`

**List my complaints**

Authentication: Bearer token required

Returns the signed-in user's complaints, newest first, with pagination metadata in `meta.pagination`.

**Query parameters**

| Name | Type | Required | Notes |
| --- | --- | --- | --- |
| `status` | `submitted` \| `under_review` \| `resolved` \| `dismissed` \| null | no | Review state. |
| `page` | integer | no | 1-based page number. min `1`, default `1` |
| `page_size` | integer | no | Number of items per page. min `1`, max `100`, default `20` |
| `sort_by` | string \| null | no | Field name to sort by. |
| `sort_order` | `asc` \| `desc` | no | Sort direction. default `asc` |

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | array of [`ComplaintResponse`](#schema-complaintresponse) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Validation Error |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": [
    {
      "id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
      "created_at": "2026-08-06T18:20:11.482Z",
      "updated_at": "2026-08-06T18:20:11.482Z",
      "ticket_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
      "complaint_type": "wrong_information",
      "description": "Is this still available?",
      "status": "submitted",
      "resolution": "string",
      "resolved_at": "2026-08-06T18:20:11.482Z"
    }
  ],
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `POST /api/v1/support/complaints`

**Submit a complaint**

Authentication: Bearer token required

Records a complaint and raises a ticket to track it, so the customer has one reference to quote whichever way they got in touch.

Pass `ticket_id` to attach the complaint to a ticket that already exists instead of opening another.

**Request body** (`application/json`, `ComplaintCreate`)

| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `complaint_type` | `wrong_information` \| `agent_behaviour` \| `late_response` \| `payment_issue` \| `booking_issue` \| `property_condition` \| `other` | yes | What the complaint is about. |
| `description` | string | yes | The complaint in the customer's words. min length `10`, max length `5000` |
| `subject` | string \| null | no | Summary for the tracking ticket; derived from the type when omitted. |
| `ticket_id` | string (uuid) \| null | no | Attach to an existing ticket instead of raising one. |

**Example request**

```json
{
  "complaint_type": "wrong_information",
  "description": "The listing said three bedrooms but the flat has two."
}
```

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `201` | [`ComplaintResponse`](#schema-complaintresponse) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `404` | [`ErrorResponse`](#schema-errorresponse) | Not Found |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Validation Error |

**Example response** (`201`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
    "created_at": "2026-08-06T18:20:11.482Z",
    "updated_at": "2026-08-06T18:20:11.482Z",
    "ticket_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
    "complaint_type": "wrong_information",
    "description": "Is this still available?",
    "status": "submitted",
    "resolution": "string",
    "resolved_at": "2026-08-06T18:20:11.482Z"
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `GET /api/v1/support/refunds`

**List my refund requests**

Authentication: Bearer token required

Returns the signed-in user's refund requests, newest first, with pagination metadata in `meta.pagination`.

**Query parameters**

| Name | Type | Required | Notes |
| --- | --- | --- | --- |
| `status` | `pending` \| `approved` \| `rejected` \| `processing` \| `completed` \| null | no | Workflow state. |
| `page` | integer | no | 1-based page number. min `1`, default `1` |
| `page_size` | integer | no | Number of items per page. min `1`, max `100`, default `20` |
| `sort_by` | string \| null | no | Field name to sort by. |
| `sort_order` | `asc` \| `desc` | no | Sort direction. default `asc` |

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | array of [`RefundResponse`](#schema-refundresponse) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Validation Error |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": [
    {
      "id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
      "created_at": "2026-08-06T18:20:11.482Z",
      "updated_at": "2026-08-06T18:20:11.482Z",
      "ticket_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
      "amount": "string",
      "currency": "string",
      "reason": "string",
      "status": "pending",
      "decision_note": "string",
      "processed_at": "2026-08-06T18:20:11.482Z"
    }
  ],
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `POST /api/v1/support/refunds`

**Request a refund**

Authentication: Bearer token required

Opens a refund request and raises a ticket to track it.

The request moves through **pending → approved → processing → completed**, or is **rejected** with a reason. It opens as `pending`.

`amount` is a decimal string, never a float — this figure is quoted back to the customer and would be reconciled against a payment processor, and binary rounding has no place in either.

**Request body** (`application/json`, `RefundCreate`)

| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `amount` | number \| string | yes | Amount asked for. |
| `currency` | string | no | ISO 4217 currency code. min length `3`, max length `3`, default `PKR` |
| `reason` | string | yes | Why the refund is being asked for. min length `10`, max length `5000` |
| `ticket_id` | string (uuid) \| null | no | Attach to an existing ticket instead of raising one. |

**Example request**

```json
{
  "amount": "250000",
  "currency": "PKR",
  "reason": "Cancelled the booking within the 7-day window."
}
```

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `201` | [`RefundResponse`](#schema-refundresponse) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `404` | [`ErrorResponse`](#schema-errorresponse) | Not Found |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Validation Error |

**Example response** (`201`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
    "created_at": "2026-08-06T18:20:11.482Z",
    "updated_at": "2026-08-06T18:20:11.482Z",
    "ticket_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
    "amount": "string",
    "currency": "string",
    "reason": "string",
    "status": "pending",
    "decision_note": "string",
    "processed_at": "2026-08-06T18:20:11.482Z"
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `GET /api/v1/support/refunds/summary`

**My refund position**

Authentication: Bearer token required

Returns how many refund requests are still awaiting a decision and what they are worth in total.

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`RefundSummary`](#schema-refundsummary) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "pending": 1,
    "outstanding_amount": "string",
    "currency": "string"
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `POST /api/v1/support/escalate`

**Escalate to a human agent**

Authentication: Bearer token required

Hands a conversation to a human agent and returns a reference plus an expected wait.

Pass `ticket_id` to escalate an existing ticket. Omit it and a ticket is raised first, so a customer who has not filed anything can still reach a person in one call.

The ticket is marked escalated and lifted to `high` priority. An already-resolved ticket is rejected with a 409 — raise a new one.

**Request body** (`application/json`, `EscalationRequest`)

| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `ticket_id` | string (uuid) \| null | no | Ticket to escalate. Omit and a new one is raised, so a customer who has not filed anything yet can still reach a person. |
| `reason` | string \| null | no | Why the assistant could not help. |

**Example request**

```json
{
  "ticket_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
  "reason": "string"
}
```

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`EscalationResponse`](#schema-escalationresponse) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `404` | [`ErrorResponse`](#schema-errorresponse) | Not Found |
| `409` | [`ErrorResponse`](#schema-errorresponse) | Conflict |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Validation Error |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "ticket": {
      "id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
      "created_at": "2026-08-06T18:20:11.482Z",
      "updated_at": "2026-08-06T18:20:11.482Z",
      "ticket_number": "string",
      "category": "booking_issue",
      "priority": "low",
      "status": "open",
      "subject": "3 Bed Apartment in Gulberg",
      "description": "Is this still available?",
      "assigned_to": "string",
      "escalated": true,
      "resolved_at": "2026-08-06T18:20:11.482Z"
    },
    "reference": "string",
    "estimated_wait_minutes": 1,
    "message": "Is this still available?"
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

### Company

Company profile, offices, working hours and services.

#### `GET /api/v1/company`

**Company profile**

Authentication: public

Returns the agency's profile: what it does, the services it offers, office hours, every branch with its coordinates, contact details and social links.

`visit_hours` is the window viewings can be booked in — a two-item list of `HH:MM` strings — and matches the rule the visit endpoints enforce.

This endpoint is **public**: a footer or contact page needs it before anyone has signed in.

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`CompanyResponse`](#schema-companyresponse) | Successful Response |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "name": "Ayesha Khan",
    "tagline": "string",
    "description": "Is this still available?",
    "founded_year": 1,
    "email": "you@example.com",
    "phone": "+92 300 1234567",
    "whatsapp": "string",
    "website": "string",
    "services": [
      "string"
    ],
    "working_hours": [
      {
        "days": "string",
        "opens": "string",
        "closes": "string",
        "is_closed": true
      }
    ],
    "branches": [
      {
        "name": "Ayesha Khan",
        "city": "Lahore",
        "address": "Gulberg III, Lahore",
        "phone": "+92 300 1234567",
        "latitude": 1.0,
        "longitude": 1.0,
        "is_head_office": true
      }
    ],
    "social_links": {},
    "visit_hours": [
      "string"
    ]
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `GET /api/v1/company/branches`

**List offices**

Authentication: public

Returns the agency's offices, each with its address, phone number and coordinates so it can be pinned on a map.

Pass `city` to narrow to one city.

**Query parameters**

| Name | Type | Required | Notes |
| --- | --- | --- | --- |
| `city` | string \| null | no | Restrict to one city. |

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | array of [`BranchResponse`](#schema-branchresponse) | Successful Response |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Validation Error |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": [
    {
      "name": "Ayesha Khan",
      "city": "Lahore",
      "address": "Gulberg III, Lahore",
      "phone": "+92 300 1234567",
      "latitude": 1.0,
      "longitude": 1.0,
      "is_head_office": true
    }
  ],
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

### Notifications

The signed-in user's notification feed: unread counts, marking read and removing entries.

#### `GET /api/v1/notifications`

**List my notifications**

Authentication: Bearer token required

Returns the signed-in user's feed, newest first, with pagination metadata in `meta.pagination`.

Filter with `category` to show one grouping, or `unread=true` for only what has not been seen.

Each entry carries an `icon` identifier and an optional `action_url` for the interface to navigate to when it is clicked.

**Query parameters**

| Name | Type | Required | Notes |
| --- | --- | --- | --- |
| `category` | `chat` \| `search` \| `property` \| `support` \| `account` \| `system` \| `image` \| null | no | Restrict to one grouping. |
| `unread` | boolean | no | Only entries not yet seen. default `False` |
| `page` | integer | no | 1-based page number. min `1`, default `1` |
| `page_size` | integer | no | Number of items per page. min `1`, max `100`, default `20` |
| `sort_by` | string \| null | no | Field name to sort by. |
| `sort_order` | `asc` \| `desc` | no | Sort direction. default `asc` |

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | array of [`NotificationResponse`](#schema-notificationresponse) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Validation Error |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": [
    {
      "id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
      "created_at": "2026-08-06T18:20:11.482Z",
      "updated_at": "2026-08-06T18:20:11.482Z",
      "type": "chat_completed",
      "category": "chat",
      "priority": "low",
      "title": "3 Bed Apartment in Gulberg",
      "message": "Is this still available?",
      "icon": "string",
      "read": true,
      "read_at": "2026-08-06T18:20:11.482Z",
      "action_url": "https://queryly.pk/example",
      "metadata": {}
    }
  ],
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `DELETE /api/v1/notifications`

**Clear my notifications**

Authentication: Bearer token required

Removes every entry from the signed-in user's feed. This cannot be undone.

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`ClearedResponse`](#schema-clearedresponse) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "deleted": 1
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `GET /api/v1/notifications/unread-count`

**My unread count**

Authentication: Bearer token required

Returns how many entries the signed-in user has not seen, in total and per grouping.

The total is **cached** — a badge is read on nearly every page load while it changes rarely — and adjusted as entries are read or removed. A cache miss falls back to counting in the database, so the number is always correct, just occasionally slower.

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`UnreadCountResponse`](#schema-unreadcountresponse) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "unread": 1,
    "by_category": {}
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `PATCH /api/v1/notifications/read-all`

**Mark everything read**

Authentication: Bearer token required

Marks every unread entry as seen and returns how many changed.

Only unread rows are touched, so the `read_at` stamps already on earlier entries are preserved and the returned count is meaningful.

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`MarkedReadResponse`](#schema-markedreadresponse) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "updated": 1
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `PATCH /api/v1/notifications/{notification_id}/read`

**Mark one read**

Authentication: Bearer token required

Marks a single entry as seen.

**Idempotent** — marking an already-read entry succeeds and leaves its original `read_at` intact.

An entry belonging to another account answers 404, not 403: a 403 would confirm the identifier is real.

**Path parameters**

| Name | Type | Required | Notes |
| --- | --- | --- | --- |
| `notification_id` | string (uuid) | yes | Notification identifier. |

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`NotificationResponse`](#schema-notificationresponse) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `404` | [`ErrorResponse`](#schema-errorresponse) | Not Found |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Validation Error |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
    "created_at": "2026-08-06T18:20:11.482Z",
    "updated_at": "2026-08-06T18:20:11.482Z",
    "type": "chat_completed",
    "category": "chat",
    "priority": "low",
    "title": "3 Bed Apartment in Gulberg",
    "message": "Is this still available?",
    "icon": "string",
    "read": true,
    "read_at": "2026-08-06T18:20:11.482Z",
    "action_url": "https://queryly.pk/example",
    "metadata": {}
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `DELETE /api/v1/notifications/{notification_id}`

**Delete a notification**

Authentication: Bearer token required

Removes one entry from the signed-in user's feed.

**Path parameters**

| Name | Type | Required | Notes |
| --- | --- | --- | --- |
| `notification_id` | string (uuid) | yes | Notification identifier. |

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`ClearedResponse`](#schema-clearedresponse) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `404` | [`ErrorResponse`](#schema-errorresponse) | Not Found |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Validation Error |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "deleted": 1
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

### Activity

An audit timeline of the actions taken on an account.

#### `GET /api/v1/activity`

**My activity timeline**

Authentication: Bearer token required

Returns the signed-in user's audit timeline, newest first, with pagination metadata in `meta.pagination`.

Every entry records what was done, when, and — where the deployment sits behind a trusted proxy — the address and client it came from. Filter with `type` to show one kind of action.

The timeline is append-only: nothing edits an entry in place, because a record that can be quietly rewritten is not an audit trail.

**Query parameters**

| Name | Type | Required | Notes |
| --- | --- | --- | --- |
| `type` | `user_registered` \| `login` \| `logout` \| `chat_started` \| `message_sent` \| `image_generated` \| `property_search` \| `nearby_search` \| `web_search` \| `visit_scheduled` \| `property_enquiry` \| `support_ticket` \| `complaint` \| `refund` \| `profile_updated` \| `avatar_changed` \| `password_changed` \| `theme_changed` \| `accent_changed` \| `onboarding_completed` \| `account_deleted` \| null | no | Restrict to one kind of action. |
| `page` | integer | no | 1-based page number. min `1`, default `1` |
| `page_size` | integer | no | Number of items per page. min `1`, max `100`, default `20` |
| `sort_by` | string \| null | no | Field name to sort by. |
| `sort_order` | `asc` \| `desc` | no | Sort direction. default `asc` |

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | array of [`ActivityResponse`](#schema-activityresponse) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Validation Error |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": [
    {
      "id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
      "created_at": "2026-08-06T18:20:11.482Z",
      "updated_at": "2026-08-06T18:20:11.482Z",
      "activity_type": "user_registered",
      "title": "3 Bed Apartment in Gulberg",
      "description": "Is this still available?",
      "metadata": {},
      "ip_address": "string",
      "user_agent": "string"
    }
  ],
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `DELETE /api/v1/activity`

**Clear my timeline**

Authentication: Bearer token required

Erases the signed-in user's activity history. This cannot be undone.

Erasing the timeline does **not** erase the records it describes: the conversations, tickets and visits themselves are untouched.

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`ClearedResponse`](#schema-clearedresponse) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "deleted": 1
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `GET /api/v1/activity/recent`

**My recent activity**

Authentication: Bearer token required

Returns the signed-in user's most recent actions without pagination — the shape a dashboard widget wants.

**Query parameters**

| Name | Type | Required | Notes |
| --- | --- | --- | --- |
| `limit` | integer | no | Largest number of entries. min `1`, max `100`, default `20` |

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | array of [`ActivityResponse`](#schema-activityresponse) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Validation Error |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": [
    {
      "id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
      "created_at": "2026-08-06T18:20:11.482Z",
      "updated_at": "2026-08-06T18:20:11.482Z",
      "activity_type": "user_registered",
      "title": "3 Bed Apartment in Gulberg",
      "description": "Is this still available?",
      "metadata": {},
      "ip_address": "string",
      "user_agent": "string"
    }
  ],
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

### Uploads

Local file storage for avatars and chat attachments. Every upload is validated by its bytes, not by the content type the client claims.

#### `POST /api/v1/upload/avatar`

**Upload an avatar**

Authentication: Bearer token required

Stores a profile picture and sets it on the signed-in account.

**Accepted:** `image/jpeg`, `image/png`, `image/webp`. Narrower than an attachment on purpose — an avatar is re-displayed in a fixed frame, so an animated GIF has nothing to offer there.

**The format is read from the file's bytes**, never from the `Content-Type` you send or the filename's extension; both are trivially forged. A file whose leading bytes are not a supported image is rejected with a 422 whatever it claims to be.

The stored path is generated server-side from a UUID, so your filename never touches the filesystem — it is echoed back as `filename` for display and otherwise ignored.

**Request body** (`multipart/form-data`, `Body_upload_avatar_api_v1_upload_avatar_post`)

| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `file` | string | yes | The image to store. |

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `201` | [`UploadResponse`](#schema-uploadresponse) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `413` | [`ErrorResponse`](#schema-errorresponse) | Content Too Large |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Unprocessable Content |

**Example response** (`201`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "key": "string",
    "url": "https://queryly.pk/example",
    "filename": "string",
    "content_type": "string",
    "size_bytes": 1
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `POST /api/v1/upload/attachment`

**Upload an attachment**

Authentication: Bearer token required

Stores a file and returns its metadata, ready to attach to a chat message.

**Accepted:** `application/pdf`, `application/vnd.openxmlformats-officedocument.wordprocessingml.document`, `image/gif`, `image/jpeg`, `image/png`, `image/webp`, `text/plain`.

As with an avatar, the format is determined from the **bytes**. A plain-text file has no magic number — any byte sequence is valid text — so it is accepted on the strength of decoding as UTF-8 and containing no NUL byte instead.

Persist the returned `key`, not the `url`: a change of storage backend invalidates a URL but not a key.

**Request body** (`multipart/form-data`, `Body_upload_attachment_api_v1_upload_attachment_post`)

| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `file` | string | yes | The file to store. |

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `201` | [`UploadResponse`](#schema-uploadresponse) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `413` | [`ErrorResponse`](#schema-errorresponse) | Content Too Large |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Unprocessable Content |

**Example response** (`201`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "key": "string",
    "url": "https://queryly.pk/example",
    "filename": "string",
    "content_type": "string",
    "size_bytes": 1
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `DELETE /api/v1/upload/{key}`

**Delete an uploaded file**

Authentication: Bearer token required

Removes a stored file by its storage key, e.g. `attachments/6f1c9a2e.png`.

Removing a file that is already gone is **not** an error — the caller's intent, that the file no longer exist, already holds.

**Path parameters**

| Name | Type | Required | Notes |
| --- | --- | --- | --- |
| `key` | string | yes | Storage key of the file. |

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`ClearedResponse`](#schema-clearedresponse) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Validation Error |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "deleted": 1
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

### Image Generation

AI image generation behind a provider abstraction, with the prompt, parameters and result recorded per user.

#### `POST /api/v1/images/generate`

**Generate an image**

Authentication: Bearer token required

Generates an image from a prompt and returns the job.

**Check `status`.** A provider failure comes back as `201` with `status: "failed"` and the reason in `error` — not as an HTTP error. The job row is written before the provider is called, and raising would roll the transaction back and take that record with it, so a failed attempt would vanish from your history instead of explaining itself. `image_url` is populated only when `status` is `completed`.

`quality` defaults to your saved preference. `seed` reproduces an earlier result — read it off a previous job and send it back.

Providers sit behind an abstraction; `provider` selects one. Naming an unconfigured provider **is** a 502, and writes no history: nothing was attempted, and the message says exactly what that provider would need. Call `GET /images/statistics` for the ones available.

**Request body** (`application/json`, `GenerateImageRequest`)

| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `prompt` | string | yes | What to draw. min length `3`, max length `2000` |
| `negative_prompt` | string \| null | no | What to keep out of the image. |
| `width` | integer | no | Width in pixels. min `128.0`, max `2048.0`, default `1024` |
| `height` | integer | no | Height in pixels. min `128.0`, max `2048.0`, default `1024` |
| `seed` | integer \| null | no | Seed to reproduce an earlier result. Omit for a fresh one. |
| `quality` | `low` \| `standard` \| `high` \| null | no | Fidelity to request. Defaults to your saved preference. |
| `provider` | `pollinations` \| `openai` \| `flux` \| `stable_diffusion` \| `comfyui` \| null | no | Provider to use. Defaults to the deployment's. Naming one that is not configured returns a 502 saying what it would need. |

**Example request**

```json
{
  "height": 1024,
  "negative_prompt": "text, watermark, people",
  "prompt": "A sunlit apartment balcony overlooking Islamabad, golden hour",
  "width": 1024
}
```

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `201` | [`GeneratedImageResponse`](#schema-generatedimageresponse) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Unprocessable Content |
| `502` | [`ErrorResponse`](#schema-errorresponse) | Bad Gateway |

**Example response** (`201`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
    "created_at": "2026-08-06T18:20:11.482Z",
    "updated_at": "2026-08-06T18:20:11.482Z",
    "prompt": "string",
    "negative_prompt": "string",
    "provider": "pollinations",
    "status": "pending",
    "quality": "low",
    "width": 1,
    "height": 1,
    "seed": 1,
    "image_url": "https://queryly.pk/example",
    "error": "string",
    "generation_time_ms": 1
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `GET /api/v1/images/history`

**My generated images**

Authentication: Bearer token required

Returns the signed-in user's generation history, newest first, with pagination metadata in `meta.pagination`.

Failed jobs are included and carry the reason in `error`; filter with `status` to hide them.

**Query parameters**

| Name | Type | Required | Notes |
| --- | --- | --- | --- |
| `status` | `pending` \| `processing` \| `completed` \| `failed` \| null | no | Lifecycle state. |
| `page` | integer | no | 1-based page number. min `1`, default `1` |
| `page_size` | integer | no | Number of items per page. min `1`, max `100`, default `20` |
| `sort_by` | string \| null | no | Field name to sort by. |
| `sort_order` | `asc` \| `desc` | no | Sort direction. default `asc` |

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | array of [`GeneratedImageResponse`](#schema-generatedimageresponse) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Validation Error |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": [
    {
      "id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
      "created_at": "2026-08-06T18:20:11.482Z",
      "updated_at": "2026-08-06T18:20:11.482Z",
      "prompt": "string",
      "negative_prompt": "string",
      "provider": "pollinations",
      "status": "pending",
      "quality": "low",
      "width": 1,
      "height": 1,
      "seed": 1,
      "image_url": "https://queryly.pk/example",
      "error": "string",
      "generation_time_ms": 1
    }
  ],
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `GET /api/v1/images/statistics`

**My image statistics**

Authentication: Bearer token required

Returns how many generation jobs the signed-in user has run, split by outcome, plus the providers this deployment can currently use.

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`ImageStatisticsResponse`](#schema-imagestatisticsresponse) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "total": 1,
    "completed": 1,
    "failed": 1,
    "providers_available": [
      "string"
    ]
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `GET /api/v1/images/{image_id}`

**Get a generated image**

Authentication: Bearer token required

Returns one of the signed-in user's generation jobs, with the prompt it ran, the parameters used and the seed — everything needed to reproduce it.

**Path parameters**

| Name | Type | Required | Notes |
| --- | --- | --- | --- |
| `image_id` | string (uuid) | yes | Generated-image identifier. |

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`GeneratedImageResponse`](#schema-generatedimageresponse) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `404` | [`ErrorResponse`](#schema-errorresponse) | Not Found |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Validation Error |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
    "created_at": "2026-08-06T18:20:11.482Z",
    "updated_at": "2026-08-06T18:20:11.482Z",
    "prompt": "string",
    "negative_prompt": "string",
    "provider": "pollinations",
    "status": "pending",
    "quality": "low",
    "width": 1,
    "height": 1,
    "seed": 1,
    "image_url": "https://queryly.pk/example",
    "error": "string",
    "generation_time_ms": 1
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `DELETE /api/v1/images/{image_id}`

**Delete a generated image**

Authentication: Bearer token required

Removes a generation job and the file it produced.

The file is removed first: if that fails the row is kept, so a history entry never points at a file that is gone. An orphaned file is a housekeeping problem; an orphaned reference is a broken page.

**Path parameters**

| Name | Type | Required | Notes |
| --- | --- | --- | --- |
| `image_id` | string (uuid) | yes | Generated-image identifier. |

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`ClearedResponse`](#schema-clearedresponse) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `404` | [`ErrorResponse`](#schema-errorresponse) | Not Found |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Validation Error |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "deleted": 1
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

### Settings

Interface and behaviour preferences, plus the safe subset of the deployment configuration a frontend needs at boot.

#### `GET /api/v1/settings`

**Get my settings**

Authentication: Bearer token required

Returns every preference the signed-in user holds: theme, accent colour, language, timezone, interface toggles and the defaults applied to search and image generation.

A user who has never opened the settings screen gets a complete object of defaults rather than an empty one, so a client never has to handle a missing field.

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`SettingsResponse`](#schema-settingsresponse) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "theme": "light",
    "accent_color": "string",
    "language": "string",
    "timezone": "string",
    "sidebar_collapsed": true,
    "animations_enabled": true,
    "notifications_enabled": true,
    "sound_enabled": true,
    "image_quality": "low",
    "search_radius_meters": 1,
    "ai_model": "string"
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `PATCH /api/v1/settings`

**Update my settings**

Authentication: Bearer token required

Applies a partial update. **Only the keys actually present are written**, so sending one toggle does not reset the rest to their defaults.

`accent_color` must be one of the palettes the deployment ships — read them from `GET /app/config`. `search_radius_meters` is bounded by the same endpoint's minimum and maximum.

Returns the complete settings object, not just what changed.

**Request body** (`application/json`, `UpdateSettingsRequest`)

| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `theme` | `light` \| `dark` \| `system` \| null | no | Colour scheme. |
| `accent_color` | string \| null | no | Accent colour. |
| `language` | string \| null | no | Preferred language tag. |
| `timezone` | string \| null | no | IANA timezone name. |
| `sidebar_collapsed` | boolean \| null | no | Whether the sidebar starts collapsed. |
| `animations_enabled` | boolean \| null | no | Whether transitions are animated. |
| `notifications_enabled` | boolean \| null | no | Whether notifications are delivered. |
| `sound_enabled` | boolean \| null | no | Whether notifications play a sound. |
| `image_quality` | `low` \| `standard` \| `high` \| null | no | Fidelity requested for generated images. |
| `search_radius_meters` | integer \| null | no | Default radius for a nearby search, in metres. |
| `ai_model` | string \| null | no | Preferred chat model. |

**Example request**

```json
{
  "accent_color": "violet",
  "search_radius_meters": 8000,
  "sidebar_collapsed": true,
  "theme": "dark"
}
```

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`SettingsResponse`](#schema-settingsresponse) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Unprocessable Content |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "theme": "light",
    "accent_color": "string",
    "language": "string",
    "timezone": "string",
    "sidebar_collapsed": true,
    "animations_enabled": true,
    "notifications_enabled": true,
    "sound_enabled": true,
    "image_quality": "low",
    "search_radius_meters": 1,
    "ai_model": "string"
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `GET /api/v1/onboarding`

**Get onboarding status**

Authentication: Bearer token required

Returns whether the signed-in user still needs the first-run flow, along with the steps to walk them through.

Once `completed` is `true` it stays true — the flow is never shown again for that account.

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`OnboardingStatus`](#schema-onboardingstatus) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "completed": true,
    "steps": [
      {
        "key": "string",
        "title": "3 Bed Apartment in Gulberg",
        "description": "Is this still available?"
      }
    ]
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `POST /api/v1/onboarding/complete`

**Complete onboarding**

Authentication: Bearer token required

Marks the first-run flow as finished. After this the user is never asked again.

**Idempotent** — completing an already-completed flow succeeds, so a client retrying a flaky request does not have to special-case it.

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`OnboardingStatus`](#schema-onboardingstatus) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "completed": true,
    "steps": [
      {
        "key": "string",
        "title": "3 Bed Apartment in Gulberg",
        "description": "Is this still available?"
      }
    ]
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `GET /api/v1/app/config`

**Application configuration**

Authentication: public

Returns the deployment configuration a client needs at boot: the product name and version, the upload limit, the languages, themes and accent palettes available, the search-radius bounds, and which features are wired up.

Build pickers and validators from this rather than hard-coding lists that drift from the server.

The payload is an **allow-list**, hand-picked field by field, so a credential added to the settings object can never appear here.

This endpoint is **public**: a client needs it before anyone signs in.

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`AppConfigResponse`](#schema-appconfigresponse) | Successful Response |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "app_name": "string",
    "version": "string",
    "environment": "string",
    "api_prefix": "string",
    "max_upload_size_mb": 1.0,
    "supported_languages": [
      "string"
    ],
    "supported_themes": [
      "string"
    ],
    "supported_accent_colors": [
      "string"
    ],
    "image_quality_options": [
      "string"
    ],
    "default_search_radius_meters": 1,
    "min_search_radius_meters": 1,
    "max_search_radius_meters": 1,
    "features": {
      "ai_chat": true,
      "web_search": true,
      "maps": true,
      "image_generation": true,
      "streaming": true
    }
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

### Operations

Runtime telemetry and housekeeping: request and cache counters, upstream latency, a deep health report, and the background maintenance jobs. Every route here is restricted to superusers apart from the health report, which orchestrators must reach.

#### `GET /api/v1/system/metrics`

**Runtime metrics for this worker**

Authentication: Bearer token required

Everything measured since this process started: request counts and durations (mean, p50, p95, p99, maximum), the slowest recent requests with their request ids, cache hit and miss rates per namespace, latency and failure counts for Groq, Tavily, Nominatim and Overpass, rate-limit rejections, streaming counts and background-task runs.

Percentiles are read off fixed buckets, so a reported p95 is the upper edge of the bucket it falls into rather than an exact sample.

Behind several workers each reply covers the worker that answered.

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`MetricsResponse`](#schema-metricsresponse) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `403` | [`ErrorResponse`](#schema-errorresponse) | Forbidden |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "uptime_seconds": 1.0,
    "requests": {
      "total": 1,
      "per_second": 1.0,
      "client_errors": 1,
      "server_errors": 1,
      "by_status_class": {},
      "slow": 1,
      "duration": {},
      "slowest_recent": [
        {}
      ],
      "endpoints": {}
    },
    "cache": {
      "hits": 1,
      "misses": 1,
      "lookups": 1,
      "hit_rate": 1.0,
      "miss_rate": 1.0,
      "writes": 1,
      "invalidations": 1,
      "errors": 1,
      "namespaces": {}
    },
    "upstreams": {},
    "rate_limiting": {},
    "streaming": {},
    "background_tasks": {}
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `DELETE /api/v1/system/metrics`

**Reset the metrics counters**

Authentication: Bearer token required

Clears every counter and returns the snapshot taken immediately before. Useful right after a deployment, when the numbers from the previous release would otherwise be averaged into the new one.

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`MetricsResponse`](#schema-metricsresponse) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `403` | [`ErrorResponse`](#schema-errorresponse) | Forbidden |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "uptime_seconds": 1.0,
    "requests": {
      "total": 1,
      "per_second": 1.0,
      "client_errors": 1,
      "server_errors": 1,
      "by_status_class": {},
      "slow": 1,
      "duration": {},
      "slowest_recent": [
        {}
      ],
      "endpoints": {}
    },
    "cache": {
      "hits": 1,
      "misses": 1,
      "lookups": 1,
      "hit_rate": 1.0,
      "miss_rate": 1.0,
      "writes": 1,
      "invalidations": 1,
      "errors": 1,
      "namespaces": {}
    },
    "upstreams": {},
    "rate_limiting": {},
    "streaming": {},
    "background_tasks": {}
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `GET /api/v1/system/cache`

**Cache state and effectiveness**

Authentication: Bearer token required

What the cache currently holds, per namespace, alongside the hit and miss counters and the Redis connection-pool usage behind it.

Entry counts come from a scan and are a snapshot rather than a live figure. A namespace reporting `error` could not be read; the cache itself keeps working, because every operation on it fails open.

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`CacheReport`](#schema-cachereport) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `403` | [`ErrorResponse`](#schema-errorresponse) | Forbidden |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "enabled": true,
    "default_ttl_seconds": 1,
    "namespaces": {},
    "effectiveness": {
      "hits": 1,
      "misses": 1,
      "lookups": 1,
      "hit_rate": 1.0,
      "miss_rate": 1.0,
      "writes": 1,
      "invalidations": 1,
      "errors": 1,
      "namespaces": {}
    },
    "redis": {},
    "in_flight_requests": 0
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `DELETE /api/v1/system/cache`

**Purge cached payloads**

Authentication: Bearer token required

Deletes cached application payloads, either from one namespace or from all of them.

This is a blunt instrument kept for incidents — a bad deploy that cached wrong answers, say. Ordinary invalidation happens on its own when the underlying data changes, so reaching for this in normal operation usually means something upstream is not invalidating.

**Request body** (`application/json`, `CachePurgeRequest`)

| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `namespace` | string \| null | no | Namespace to empty. Omit to clear every application namespace. |

**Example request**

```json
{
  "namespace": "string"
}
```

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`CachePurgeResult`](#schema-cachepurgeresult) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `403` | [`ErrorResponse`](#schema-errorresponse) | Forbidden |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Validation Error |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "removed": 1,
    "namespace": "string"
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `GET /api/v1/system/health`

**Deep health report**

Authentication: public

A fuller picture than `/health`: dependency status alongside the pressure the process is under — connection-pool usage for PostgreSQL and Redis, upstream latency, throughput, error counts and cache hit rate.

Open deliberately, so an orchestrator can read it without holding credentials. It exposes no user data and no configuration secrets: dependency **hostnames are redacted** here, because an anonymous caller has no use for them and they name the infrastructure. An administrator reads them from `/admin/statistics/database` and `/admin/statistics/redis`.

The status follows the same rule as the probes: one failing dependency is `degraded`, all of them failing is `unhealthy`. Use `/health/ready` for a readiness gate — this endpoint always answers `200` so the report itself stays readable while things are broken.

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `200` | [`SystemHealthReport`](#schema-systemhealthreport) | Successful Response |

**Example response** (`200`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "status": "string",
    "version": "string",
    "environment": "string",
    "uptime_seconds": 1.0,
    "components": [
      {}
    ],
    "database": {},
    "redis": {},
    "upstreams": {},
    "requests": {},
    "cache": {},
    "http": {}
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

#### `POST /api/v1/system/maintenance`

**Run the housekeeping jobs**

Authentication: Bearer token required

Runs the background cleanups: abandoned conversations, expired provider-cache rows, aged search history, rotated log files and orphaned uploads.

By default the jobs are scheduled and the response returns immediately — they run after it has been sent, which is what makes them safe to trigger from a cron ping. Pass `wait: true` to run them inline and receive the per-job results.

Each job takes a short Redis lock, so triggering this on every worker at once still does the work once. Deletes are batched, and a job that fails is reported without stopping the others.

**Request body** (`application/json`, `MaintenanceRequest`)

| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `tasks` | array of `conversations` \| `expired_cache` \| `search_history` \| `logs` \| `temporary_files` \| null | no | Jobs to run. Omit to run all of them. |
| `wait` | boolean | no | Run the jobs before answering instead of scheduling them in the background. Useful from a deployment script that needs the result; the default returns immediately and lets the jobs run after the response has been sent. default `False` |

**Example request**

```json
{
  "tasks": [
    "conversations"
  ],
  "wait": false
}
```

**Responses**

| Status | Body | Meaning |
| --- | --- | --- |
| `202` | [`MaintenanceResponse`](#schema-maintenanceresponse) | Successful Response |
| `401` | [`ErrorResponse`](#schema-errorresponse) | Unauthorized |
| `403` | [`ErrorResponse`](#schema-errorresponse) | Forbidden |
| `422` | [`ErrorResponse`](#schema-errorresponse) | Validation Error |

**Example response** (`202`)

```json
{
  "success": true,
  "message": "Request completed successfully.",
  "data": {
    "scheduled": true,
    "removed": 0,
    "tasks": [
      {
        "task": "string",
        "removed": 1,
        "duration_ms": 1.0,
        "skipped": "string",
        "error": "string"
      }
    ],
    "failed": [
      "string"
    ]
  },
  "meta": {
    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11"
  }
}
```

---

## Schema appendix

The **175 models** the endpoints above reference, alphabetically. Response envelopes (`APIResponse_*`) are omitted: every one has the same four keys described under [Response envelope](#response-envelope), and only the `data` model differs — that is the model named in each endpoint's response table.

### Schema: AIUsageSummary

What the user has spent on the model.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `total_tokens` | integer | yes | Tokens billed across every conversation. min `0.0` |
| `conversations` | integer | yes | Conversations those tokens were spent in. min `0.0` |
| `average_tokens_per_conversation` | number | yes | Mean tokens per conversation. min `0.0` |

### Schema: AccountInfoResponse

Account status and preferences, without the profile content.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `id` | string (uuid) | yes | Primary identifier of the account. |
| `email` | string (email) | yes | Email address, stored lower-cased. max length `320` |
| `username` | string | yes | Unique handle: letters, digits, dot, dash and underscore. pattern `^[a-zA-Z0-9][a-zA-Z0-9._-]*$` |
| `is_active` | boolean | yes | Whether the account may be used. |
| `is_verified` | boolean | yes | Whether the email address has been confirmed. |
| `role` | `user` \| `support_agent` \| `admin` | yes | Authorisation role of the account. |
| `is_superuser` | boolean | yes | Whether the account holds platform-wide privileges. Derived from `role`. |
| `is_deleted` | boolean | yes | Whether the account has been closed. |
| `onboarding_completed` | boolean | yes | Whether the first-run onboarding flow has been finished. |
| `timezone` | string | yes | IANA timezone name. |
| `language` | string | yes | Preferred language tag. |
| `theme` | `light` \| `dark` \| `system` | yes | Selected colour scheme. |
| `accent_color` | string | yes | Selected interface accent colour. |
| `has_profile_picture` | boolean | yes | Whether a profile picture is set. |
| `last_login` | string (date-time) \| null | no | Most recent successful sign-in, in UTC. |
| `created_at` | string (date-time) | yes | Account creation time in UTC. |
| `updated_at` | string (date-time) | yes | Last modification time in UTC. |
| `deleted_at` | string (date-time) \| null | no | Soft-deletion time in UTC. |

### Schema: ActivityEntry

One thing the user did.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `kind` | `conversation` \| `search` | yes | What kind of activity this was. |
| `title` | string | yes | Conversation title, or the query that was searched. |
| `reference` | string | yes | Identifier of the underlying record. |
| `occurred_at` | string (date-time) | yes | When it happened, in UTC. |
| `details` | object | no | Extra context, which varies by kind. |

### Schema: ActivityResponse

One entry in a user's audit timeline.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `id` | string (uuid) | yes | Primary identifier of the resource. |
| `created_at` | string (date-time) | yes | Creation time in UTC. |
| `updated_at` | string (date-time) | yes | Last modification time in UTC. |
| `activity_type` | `user_registered` \| `login` \| `logout` \| `chat_started` \| `message_sent` \| `image_generated` \| `property_search` \| `nearby_search` \| `web_search` \| `visit_scheduled` \| `property_enquiry` \| `support_ticket` \| `complaint` \| `refund` \| `profile_updated` \| `avatar_changed` \| `password_changed` \| `theme_changed` \| `accent_changed` \| `onboarding_completed` \| `account_deleted` | yes | What kind of action was taken. |
| `title` | string | yes | Short human-readable summary. |
| `description` | string \| null | no | Longer explanation. |
| `metadata` | object | no | Structured context about the action. |
| `ip_address` | string \| null | no | Address the request came from. |
| `user_agent` | string \| null | no | Client that made it. |

### Schema: ActivityType

An auditable action a user took.

One of:

- `user_registered`
- `login`
- `logout`
- `chat_started`
- `message_sent`
- `image_generated`
- `property_search`
- `nearby_search`
- `web_search`
- `visit_scheduled`
- `property_enquiry`
- `support_ticket`
- `complaint`
- `refund`
- `profile_updated`
- `avatar_changed`
- `password_changed`
- `theme_changed`
- `accent_changed`
- `onboarding_completed`
- `account_deleted`

### Schema: AddFavoriteRequest

Payload sent by a user bookmarking something.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `title` | string | yes | Display title of the bookmarked entity. min length `1`, max length `255` |
| `type` | `business` \| `place` \| `property` \| `hotel` \| `restaurant` \| `conversation` \| `search` \| `other` | no | Category of the bookmarked entity. default `other` |
| `external_id` | string | yes | Identifier of the entity in the upstream provider. min length `1`, max length `255` |
| `item_metadata` | object | no | Provider payload kept alongside the bookmark. |

### Schema: AdminActionResult

The outcome of a moderation action.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `user` | [`AdminUserDetail`](#schema-adminuserdetail) | yes | The account after the change. |
| `action` | string | yes | What was done. |

### Schema: AdminUserDetail

An account as an administrator sees it, with what it owns.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `id` | string (uuid) | yes | Account identifier. |
| `email` | string (email) | yes | Registered email address. |
| `username` | string | yes | Public handle. |
| `display_name` | string | yes | Best available human-readable name. |
| `is_active` | boolean | yes | Whether the account may be used. |
| `is_verified` | boolean | yes | Whether the address was confirmed. |
| `role` | `user` \| `support_agent` \| `admin` | yes | Authorisation role of the account. |
| `is_superuser` | boolean | yes | Whether the account holds platform privileges. Derived from `role`. |
| `is_deleted` | boolean | yes | Whether the account has been closed. |
| `last_login` | string (date-time) \| null | no | Last successful sign-in, UTC. |
| `created_at` | string (date-time) | yes | When the account was created, in UTC. |
| `deleted_at` | string (date-time) \| null | no | When it was closed, in UTC. |
| `conversations` | integer | yes | Conversations owned. min `0.0` |
| `messages` | integer | yes | Messages written and received. min `0.0` |
| `searches` | integer | yes | Searches recorded. min `0.0` |
| `favorites` | integer | yes | Bookmarks held. min `0.0` |
| `total_tokens` | integer | yes | Model tokens billed to this account. min `0.0` |

### Schema: AppConfigResponse

The deployment configuration a client may safely read.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `app_name` | string | yes | Product name. |
| `version` | string | yes | Running version. |
| `environment` | string | yes | Deployment environment. |
| `api_prefix` | string | yes | Prefix every versioned route sits behind. |
| `max_upload_size_mb` | number | yes | Largest upload accepted, in megabytes. |
| `supported_languages` | array of string | yes | Languages the interface ships with. |
| `supported_themes` | array of string | yes | Colour schemes available. |
| `supported_accent_colors` | array of string | yes | Accent palettes available. |
| `image_quality_options` | array of string | yes | Image fidelity options. |
| `default_search_radius_meters` | integer | yes | Radius used when none is set. |
| `min_search_radius_meters` | integer | yes | Smallest radius accepted. |
| `max_search_radius_meters` | integer | yes | Largest radius accepted. |
| `features` | [`FeatureFlags`](#schema-featureflags) | yes | Which capabilities are wired up. |

### Schema: AttachmentMetadata

Descriptor of a file carried by a message.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `filename` | string | yes | Original filename. max length `255` |
| `size_bytes` | integer | yes | Size of the stored file in bytes. min `0.0` |
| `mime_type` | string | yes | Content type of the stored file. max length `128` |
| `url` | string | yes | Where the file is served. max length `500` |
| `width` | integer \| null | no | Image width in pixels. |
| `height` | integer \| null | no | Image height in pixels. |

### Schema: AuthenticatedResponse

A token pair together with the account it belongs to.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `access_token` | string | yes | Short-lived token for the `Authorization` header. |
| `refresh_token` | string | yes | Long-lived token used to obtain a new pair. |
| `token_type` | string | no | Authorization scheme to use. default `bearer` |
| `expires_in` | integer | yes | Access-token lifetime in seconds. |
| `refresh_expires_in` | integer | yes | Refresh-token lifetime in seconds. |
| `user` | [`CurrentUserResponse`](#schema-currentuserresponse) | yes | The authenticated account. |

### Schema: Body_upload_attachment_api_v1_upload_attachment_post


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `file` | string | yes | The file to store. |

### Schema: Body_upload_avatar_api_v1_upload_avatar_post


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `file` | string | yes | The image to store. |

### Schema: Body_upload_my_profile_picture_api_v1_users_me_profile_picture_post


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `file` | string | yes | Image file. Allowed: image/jpeg, image/png, image/webp. |

### Schema: BranchResponse

One office.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `name` | string | yes | Name of the office. |
| `city` | string | yes | City it is in. |
| `address` | string | yes | Street address. |
| `phone` | string | yes | Contact number. |
| `latitude` | number | yes | Latitude in decimal degrees. |
| `longitude` | number | yes | Longitude in decimal degrees. |
| `is_head_office` | boolean | yes | Whether this is the head office. |

### Schema: BusinessResult

One place found near the search centre.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `name` | string | yes | Name of the place. |
| `category` | `plumber` \| `electrician` \| `mechanic` \| `barber` \| `salon` \| `restaurant` \| `cafe` \| `coffee_shop` \| `hotel` \| `airbnb` \| `hospital` \| `clinic` \| `pharmacy` \| `bank` \| `atm` \| `mosque` \| `church` \| `school` \| `university` \| `shopping_mall` \| `supermarket` \| `property_agency` \| `rental_home` \| `apartment` \| `gym` \| `coworking_space` \| `petrol_station` \| `taxi_service` \| `bus_stop` \| `train_station` \| `airport` \| `police_station` \| `government_office` \| `post_office` | yes | Category it was matched under. |
| `osm_type` | string | yes | OpenStreetMap element type: node, way or relation. |
| `osm_id` | integer | yes | OpenStreetMap element identifier. |
| `latitude` | number | yes | Latitude in decimal degrees. |
| `longitude` | number | yes | Longitude in decimal degrees. |
| `address` | string \| null | no | Street address, when tagged. |
| `city` | string \| null | no | City, when tagged. |
| `distance_meters` | number | yes | Distance from the search centre. min `0.0` |
| `osm_url` | string | yes | Link to the place on OpenStreetMap. |
| `phone` | string \| null | no | Telephone number, when tagged. |
| `website` | string \| null | no | Website, when tagged. |
| `opening_hours` | [`OpeningHours`](#schema-openinghours) \| null | no | Opening hours, when tagged. |
| `rating` | number \| null | no | Rating, when the data carries one. |
| `completeness` | number | no | How much useful detail the entry carries. min `0.0`, max `1.0`, default `0.0` |
| `popularity` | number | no | Signal of how well known the place is. min `0.0`, max `1.0`, default `0.0` |
| `rank_score` | number | no | Blended score the ordering is based on. min `0.0`, max `1.0`, default `0.0` |
| `tags` | object | no | Remaining OpenStreetMap tags. |

### Schema: CacheMetrics

Cache effectiveness across every namespace.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `hits` | integer | yes | Reads served from the cache. |
| `misses` | integer | yes | Reads that reached the source of truth. |
| `lookups` | integer | yes | Reads attempted. |
| `hit_rate` | number | yes | Share of reads that hit. min `0.0`, max `1.0` |
| `miss_rate` | number | yes | Share of reads that missed. min `0.0`, max `1.0` |
| `writes` | integer | yes | Values written into the cache. |
| `invalidations` | integer | yes | Entries or scopes invalidated on purpose. |
| `errors` | integer | yes | Cache operations that failed and were degraded past. |
| `namespaces` | object | no | The same counters, per namespace. |

### Schema: CacheNamespaceReport

What is currently stored in one cache namespace.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `entries` | integer | no | Keys currently present. default `0` |
| `ttl_seconds` | integer \| null | no | Lifetime new entries receive. |
| `error` | string \| null | no | Why the namespace could not be read. |

### Schema: CachePurgeRequest

Which cache entries to drop.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `namespace` | string \| null | no | Namespace to empty. Omit to clear every application namespace. |

### Schema: CachePurgeResult

How much was dropped from the cache.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `removed` | integer | yes | Entries deleted. |
| `namespace` | string | yes | What was cleared. |

### Schema: CacheReport

The state of the cache: what it holds and how well it is working.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `enabled` | boolean | yes | Whether caching is switched on and reachable. |
| `default_ttl_seconds` | integer | yes | Lifetime used where no namespace TTL applies. |
| `namespaces` | object | no | Entry counts and lifetimes, per namespace. |
| `effectiveness` | [`CacheMetrics`](#schema-cachemetrics) | yes | Hit and miss counters since startup. |
| `redis` | object | no | Redis health, latency and connection-pool usage. |
| `in_flight_requests` | integer | no | Pieces of work currently claimed by the de-duplication guard. default `0` |

### Schema: Campaign

Which re-engagement campaign to run.

One of:

- `come_back`
- `miss_you`
- `weekly_digest`

### Schema: CampaignRunResponse

What one run of a re-engagement job did.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `campaign` | string | yes | Which campaign ran. |
| `considered` | integer | yes | Accounts that matched the idleness criterion. |
| `sent` | integer | yes | Messages queued for delivery. |
| `skipped` | object | no | Accounts passed over, counted by reason. |

### Schema: ChangePasswordRequest

Payload accepted when an authenticated user changes their password.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `current_password` | string (password) | yes | The password currently in use. min length `1`, max length `1024` |
| `new_password` | string (password) | yes | Plaintext password; hashed before storage. min length `8`, max length `128` |

### Schema: ChatRequest

A message sent to the assistant.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `message` | string | yes | The user's message. min length `1` |
| `conversation_id` | string (uuid) \| null | no | Conversation to continue; omit to start a new one. |
| `model` | string \| null | no | Model override for this request. |
| `temperature` | number \| null | no | Sampling temperature override. |
| `max_tokens` | integer \| null | no | Completion length override. |
| `title` | string \| null | no | Title for a new conversation; derived from the message when omitted. |

### Schema: ChatResponse

The assistant's reply, with the messages that were persisted.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `conversation_id` | string (uuid) | yes | Conversation the exchange belongs to. |
| `title` | string | yes | Current conversation title. |
| `message` | [`MessageResponse`](#schema-messageresponse) | yes | The stored assistant reply. |
| `user_message` | [`MessageResponse`](#schema-messageresponse) | yes | The stored user message. |
| `model` | string | yes | Model that produced the reply. |
| `usage` | [`TokenUsageResponse`](#schema-tokenusageresponse) | yes | Tokens consumed by this exchange. |
| `finish_reason` | string \| null | no | Why generation stopped, as reported by the provider. |
| `latency_ms` | number | yes | Provider round-trip time in milliseconds. min `0.0` |
| `created` | boolean | yes | Whether this request started a new conversation. |

### Schema: ChatSummary

How much the user has chatted.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `total` | integer | yes | Conversations owned. min `0.0` |
| `archived` | integer | yes | Conversations archived. min `0.0` |
| `pinned` | integer | yes | Conversations pinned. min `0.0` |
| `messages` | integer | yes | Messages in those conversations, both roles. min `0.0` |
| `messages_sent` | integer | yes | Messages the user wrote. min `0.0` |

### Schema: ClearedResponse

How many rows a bulk delete removed.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `deleted` | integer | yes | Rows removed. min `0.0` |

### Schema: CompanyResponse

The company profile.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `name` | string | yes | Trading name. |
| `tagline` | string | yes | Strapline. |
| `description` | string | yes | What the company does. |
| `founded_year` | integer | yes | Year it was founded. |
| `email` | string | yes | General enquiries address. |
| `phone` | string | yes | Main phone number. |
| `whatsapp` | string | yes | WhatsApp number. |
| `website` | string | yes | Public website. |
| `services` | array of string | yes | Services offered. |
| `working_hours` | array of [`WorkingHoursResponse`](#schema-workinghoursresponse) | yes | Office hours. |
| `branches` | array of [`BranchResponse`](#schema-branchresponse) | yes | Offices. |
| `social_links` | object | yes | Social profiles, keyed by network. |
| `visit_hours` | array of string | yes | Earliest and latest viewing times. |

### Schema: ComplaintCreate

Payload accepted when submitting a complaint.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `complaint_type` | `wrong_information` \| `agent_behaviour` \| `late_response` \| `payment_issue` \| `booking_issue` \| `property_condition` \| `other` | yes | What the complaint is about. |
| `description` | string | yes | The complaint in the customer's words. min length `10`, max length `5000` |
| `subject` | string \| null | no | Summary for the tracking ticket; derived from the type when omitted. |
| `ticket_id` | string (uuid) \| null | no | Attach to an existing ticket instead of raising one. |

### Schema: ComplaintResponse

A recorded complaint.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `id` | string (uuid) | yes | Primary identifier of the resource. |
| `created_at` | string (date-time) | yes | Creation time in UTC. |
| `updated_at` | string (date-time) | yes | Last modification time in UTC. |
| `ticket_id` | string (uuid) | yes | Ticket tracking this complaint. |
| `complaint_type` | `wrong_information` \| `agent_behaviour` \| `late_response` \| `payment_issue` \| `booking_issue` \| `property_condition` \| `other` | yes | What it is about. |
| `description` | string | yes | The complaint as submitted. |
| `status` | `submitted` \| `under_review` \| `resolved` \| `dismissed` | yes | Where it is in its review. |
| `resolution` | string \| null | no | What was done about it. |
| `resolved_at` | string (date-time) \| null | no | When it was closed, UTC. |

### Schema: ComplaintStatus

Lifecycle of a complaint.

One of:

- `submitted`
- `under_review`
- `resolved`
- `dismissed`

### Schema: ComplaintType

What a complaint is about.

One of:

- `wrong_information`
- `agent_behaviour`
- `late_response`
- `payment_issue`
- `booking_issue`
- `property_condition`
- `other`

### Schema: ComponentHealth

Health report for a single infrastructure component.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `name` | string | yes | Component identifier, e.g. ``database``. |
| `status` | `healthy` \| `degraded` \| `unhealthy` | yes | Component health status. |
| `latency_ms` | number \| null | no | Round-trip latency of the probe in milliseconds. |
| `details` | object | no | Component-specific diagnostic details. |

### Schema: ConversationDetailResponse

A conversation together with a page of its transcript.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `id` | string (uuid) | yes | Primary identifier of the resource. |
| `created_at` | string (date-time) | yes | Creation time in UTC. |
| `updated_at` | string (date-time) | yes | Last modification time in UTC. |
| `user_id` | string (uuid) | yes | Owner of the conversation. |
| `title` | string | yes | Human-readable conversation title. |
| `model` | string \| null | no | Model used most recently. |
| `message_count` | integer | no | Number of stored messages. min `0.0`, default `0` |
| `usage` | [`TokenUsageResponse`](#schema-tokenusageresponse) | yes | Tokens accumulated by this conversation. |
| `last_message_at` | string (date-time) \| null | no | Time of the most recent message, in UTC. |
| `is_pinned` | boolean | no | Whether the thread is pinned to the top of the sidebar. default `False` |
| `is_archived` | boolean | no | Whether the thread is archived and hidden from the list. default `False` |
| `archived_at` | string (date-time) \| null | no | When the thread was archived, in UTC. |
| `messages` | array of [`MessageResponse`](#schema-messageresponse) | no | Messages in chronological order. |

### Schema: ConversationResponse

A conversation without its messages.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `id` | string (uuid) | yes | Primary identifier of the resource. |
| `created_at` | string (date-time) | yes | Creation time in UTC. |
| `updated_at` | string (date-time) | yes | Last modification time in UTC. |
| `user_id` | string (uuid) | yes | Owner of the conversation. |
| `title` | string | yes | Human-readable conversation title. |
| `model` | string \| null | no | Model used most recently. |
| `message_count` | integer | no | Number of stored messages. min `0.0`, default `0` |
| `usage` | [`TokenUsageResponse`](#schema-tokenusageresponse) | yes | Tokens accumulated by this conversation. |
| `last_message_at` | string (date-time) \| null | no | Time of the most recent message, in UTC. |
| `is_pinned` | boolean | no | Whether the thread is pinned to the top of the sidebar. default `False` |
| `is_archived` | boolean | no | Whether the thread is archived and hidden from the list. default `False` |
| `archived_at` | string (date-time) \| null | no | When the thread was archived, in UTC. |

### Schema: ConversationStateRequest

Whether a conversation should be pinned.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `pinned` | boolean | yes | Whether the thread should be pinned to the top. |

### Schema: ConversationStats

Aggregate chat usage for the signed-in account.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `conversations` | integer | yes | Number of conversations. min `0.0` |
| `messages` | integer | yes | Number of stored messages. min `0.0` |
| `total_tokens` | integer | yes | Tokens consumed across all conversations. min `0.0` |
| `by_role` | object | no | Message count per role. |
| `archived` | integer | no | Conversations archived. min `0.0`, default `0` |
| `pinned` | integer | no | Conversations pinned. min `0.0`, default `0` |

### Schema: Coordinates

A point on Earth.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `latitude` | number | yes | Latitude in decimal degrees. min `-90.0`, max `90.0` |
| `longitude` | number | yes | Longitude in decimal degrees. min `-180.0`, max `180.0` |

### Schema: CreateConversationRequest

Payload accepted when opening an empty conversation.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `title` | string \| null | no | Title for the thread; a placeholder is used when omitted. |

### Schema: CurrentUserResponse

The authenticated account, as returned by `/auth/me`.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `id` | string (uuid) | yes | Primary identifier of the account. |
| `email` | string | yes | Email address. |
| `username` | string | yes | Public handle. |
| `full_name` | string \| null | no | Optional display name. |
| `is_active` | boolean | yes | Whether the account may be used. |
| `is_verified` | boolean | yes | Whether the email address has been confirmed. |
| `role` | `user` \| `support_agent` \| `admin` | yes | Authorisation role of the account. |
| `is_superuser` | boolean | yes | Whether the account holds platform-wide privileges. Derived from `role`. |
| `onboarding_completed` | boolean | yes | Whether the first-run onboarding flow has been finished. |
| `last_login` | string (date-time) \| null | no | Time of the most recent successful sign-in, in UTC. |
| `created_at` | string (date-time) | yes | Account creation time in UTC. |
| `updated_at` | string (date-time) | yes | Last modification time in UTC. |

### Schema: DashboardSummary

Everything the dashboard shows, in one payload.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `chats` | [`ChatSummary`](#schema-chatsummary) | yes | Chat activity. |
| `searches` | [`SearchUsageSummary`](#schema-searchusagesummary) | yes | Search activity. |
| `favorites` | [`FavoriteSummary`](#schema-favoritesummary) | yes | Saved items. |
| `ai_usage` | [`AIUsageSummary`](#schema-aiusagesummary) | yes | Model usage. |
| `recent_activity` | array of [`ActivityEntry`](#schema-activityentry) | no | The most recent conversations and searches, newest first. |
| `since` | string (date-time) | yes | Start of the recent window, in UTC. |
| `generated_at` | string (date-time) | yes | When the summary was built, in UTC. |

### Schema: DatabaseStatistics

Row counts and connection-pool state for PostgreSQL.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `healthy` | boolean | yes | Whether the database answered a probe. |
| `latency_ms` | number \| null | no | Probe latency, in milliseconds. |
| `host` | string | no | Database host, without credentials. default `` |
| `pool` | object | no | Connection-pool counters. |
| `tables` | object | no | Row count per table. |
| `rows` | integer | yes | Rows across every counted table. min `0.0` |

### Schema: DeleteAccountRequest

Payload accepted when a user closes their own account.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `password` | string (password) | yes | The account's current password. min length `8`, max length `128` |
| `confirm` | boolean | no | Must be `true` to acknowledge the account will be closed. default `False` |
| `reason` | string \| null | no | Optional feedback about why the account is closed. |

### Schema: DeletionResult

How many conversations a delete removed.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `deleted` | integer | yes | Number of conversations deleted. min `0.0` |

### Schema: DependencyReport

Every dependency, and whether the platform can work without them.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `status` | `healthy` \| `degraded` \| `unhealthy` | yes | Aggregate status across the dependencies. |
| `checked_at` | string (date-time) | yes | When the probes ran, in UTC. |
| `required` | array of [`DependencyStatus`](#schema-dependencystatus) | no | Dependencies the service cannot serve without: PostgreSQL and Redis. |
| `optional` | array of [`DependencyStatus`](#schema-dependencystatus) | no | Dependencies whose absence degrades a feature rather than the service: Groq, Tavily, Nominatim and Overpass. |

### Schema: DependencyStatus

The state of one thing the platform depends on.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `name` | string | yes | Dependency name, such as `groq` or `overpass`. |
| `kind` | string | yes | What it is: `datastore`, `ai`, `search` or `maps`. |
| `configured` | boolean | yes | Whether this deployment has what it needs to use the dependency. |
| `healthy` | boolean | yes | Whether it answered a probe. |
| `latency_ms` | number \| null | no | Probe latency, in milliseconds. |
| `endpoint` | string \| null | no | Host or base URL, without credentials. |
| `details` | object | no | Provider-specific fields, never including secrets. |

### Schema: EditMessageRequest

Payload accepted when rewriting a message.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `content` | string | yes | The new body. min length `1` |
| `model` | string \| null | no | Model override for the new reply. |
| `temperature` | number \| null | no | Sampling temperature for the new reply. |
| `max_tokens` | integer \| null | no | Cap on the new reply's length. |

### Schema: EmailLogResponse

One delivery attempt.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `id` | string (uuid) | yes | Primary identifier of the resource. |
| `created_at` | string (date-time) | yes | Creation time in UTC. |
| `updated_at` | string (date-time) | yes | Last modification time in UTC. |
| `user_id` | string (uuid) \| null | no | Account it was sent to. |
| `email_type` | `password_reset` \| `login_alert` \| `booking_confirmation` \| `booking_cancelled` \| `booking_status` \| `contact_owner` \| `support_ticket` \| `support_reply` \| `weekly_recommendations` \| `come_back` \| `miss_you` | yes | Which message it was. |
| `recipient` | string | yes | Address it was sent to. |
| `subject` | string | yes | Subject line. |
| `status` | `pending` \| `sent` \| `failed` \| `skipped` | yes | How the attempt ended. |
| `attempts` | integer | yes | How many times delivery was tried. |
| `provider_message_id` | string \| null | no | The provider's identifier for the message, once accepted. |
| `error` | string \| null | no | Why it failed, when it did. |
| `sent_at` | string (date-time) \| null | no | When the transport accepted it. |

### Schema: EmailStatistics

How email delivery has been going.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `total` | integer | yes | Attempts recorded in the window. |
| `sent` | integer | yes | Accepted by the transport. |
| `failed` | integer | yes | Rejected or unreachable. |
| `pending` | integer | yes | Still in flight. |
| `skipped` | integer | yes | Not attempted, because sending is switched off. |
| `delivery_rate` | number | yes | Share of attempts accepted, 0 to 1. |
| `by_type` | object | no | Attempts per kind of message. |

### Schema: EmailStatus

Where a delivery attempt ended up.

One of:

- `pending`
- `sent`
- `failed`
- `skipped`

### Schema: EmailType

Which message a delivery attempt was for.

One of:

- `verification_otp`
- `welcome`
- `password_reset`
- `login_alert`
- `booking_confirmation`
- `booking_cancelled`
- `booking_status`
- `contact_owner`
- `support_ticket`
- `support_ticket_admin`
- `support_reply`
- `weekly_recommendations`
- `come_back`
- `miss_you`

### Schema: EnquirySent

Confirmation that an enquiry was passed on.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `property_id` | string (uuid) | yes | Listing that was asked about. |
| `reply_to` | string | yes | Address the owner has been asked to reply to. |
| `detail` | string | yes | What happened, in a sentence. |

### Schema: ErrorResponse

Envelope returned for every failed request.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `success` | boolean | no | Always ``false`` for errors. default `False` |
| `message` | string | no | Human-readable error message. default `An unexpected error occurred.` |
| `data` | null | no | Always ``null`` for errors. |
| `meta` | object | no | Diagnostics including ``request_id`` and ``error``. |

### Schema: EscalationRequest

Payload accepted when asking for a human agent.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `ticket_id` | string (uuid) \| null | no | Ticket to escalate. Omit and a new one is raised, so a customer who has not filed anything yet can still reach a person. |
| `reason` | string \| null | no | Why the assistant could not help. |

### Schema: EscalationResponse

The outcome of escalating to a human agent.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `ticket` | [`TicketResponse`](#schema-ticketresponse) | yes | The ticket a person will pick up. |
| `reference` | string | yes | Reference to quote when following up. |
| `estimated_wait_minutes` | integer | yes | Expected wait during office hours, in minutes. min `0.0` |
| `message` | string | yes | What to tell the customer. |

### Schema: FaqResponse

One answered question.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `id` | string | yes | Stable identifier, safe to deep-link to. |
| `category` | string | yes | Grouping in the help centre. |
| `question` | string | yes | The question. |
| `answer` | string | yes | The answer, as Markdown. |

### Schema: FavoriteCategoryCount

How many bookmarks a user holds in one category.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `type` | `business` \| `place` \| `property` \| `hotel` \| `restaurant` \| `conversation` \| `search` \| `other` | yes | Category of the bookmarked entity. |
| `label` | string | yes | Human-readable category name. |
| `count` | integer | yes | Bookmarks held in this category. min `0.0` |

### Schema: FavoriteDeletionResult

How many bookmarks a bulk delete removed.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `deleted` | integer | yes | Bookmarks removed. min `0.0` |

### Schema: FavoriteResponse

Public representation of a bookmark.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `id` | string (uuid) | yes | Primary identifier of the resource. |
| `created_at` | string (date-time) | yes | Creation time in UTC. |
| `updated_at` | string (date-time) | yes | Last modification time in UTC. |
| `user_id` | string (uuid) | yes | Owner of the favourite. |
| `title` | string | yes | Display title of the bookmarked entity. |
| `type` | `business` \| `place` \| `property` \| `hotel` \| `restaurant` \| `conversation` \| `search` \| `other` | yes | Category of the bookmarked entity. |
| `external_id` | string | yes | Identifier of the entity in the upstream provider. |
| `metadata` | object | no | Provider payload kept alongside the bookmark. |

### Schema: FavoriteStats

A user's bookmarking activity, summarised.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `total` | integer | yes | Bookmarks held in total. min `0.0` |
| `categories` | array of [`FavoriteCategoryCount`](#schema-favoritecategorycount) | no | Counts per category, largest first. |

### Schema: FavoriteSummary

What the user has saved.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `total` | integer | yes | Bookmarks held. min `0.0` |
| `by_type` | object | no | Counts per category. |

### Schema: FavoriteType

Kind of entity a user has bookmarked.

One of:

- `business`
- `place`
- `property`
- `hotel`
- `restaurant`
- `conversation`
- `search`
- `other`

### Schema: FeatureFlags

Which capabilities this deployment has wired up.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `ai_chat` | boolean | yes | Whether an AI provider key is configured. |
| `web_search` | boolean | yes | Whether a search provider key is configured. |
| `maps` | boolean | yes | Whether maps and nearby search are available. |
| `image_generation` | boolean | yes | Whether image generation is available. |
| `streaming` | boolean | yes | Whether token streaming is enabled. |

### Schema: ForgotPasswordRequest

Payload accepted when requesting a password-reset token.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `email` | string (email) | yes | Email address, stored lower-cased. max length `320` |

### Schema: FurnishingStatus

How much furniture a property comes with.

One of:

- `unfurnished`
- `semi_furnished`
- `furnished`

### Schema: GenerateImageRequest

Payload accepted when asking for an image.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `prompt` | string | yes | What to draw. min length `3`, max length `2000` |
| `negative_prompt` | string \| null | no | What to keep out of the image. |
| `width` | integer | no | Width in pixels. min `128.0`, max `2048.0`, default `1024` |
| `height` | integer | no | Height in pixels. min `128.0`, max `2048.0`, default `1024` |
| `seed` | integer \| null | no | Seed to reproduce an earlier result. Omit for a fresh one. |
| `quality` | `low` \| `standard` \| `high` \| null | no | Fidelity to request. Defaults to your saved preference. |
| `provider` | `pollinations` \| `openai` \| `flux` \| `stable_diffusion` \| `comfyui` \| null | no | Provider to use. Defaults to the deployment's. Naming one that is not configured returns a 502 saying what it would need. |

### Schema: GeneratedImageResponse

One image-generation job.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `id` | string (uuid) | yes | Primary identifier of the resource. |
| `created_at` | string (date-time) | yes | Creation time in UTC. |
| `updated_at` | string (date-time) | yes | Last modification time in UTC. |
| `prompt` | string | yes | What was asked for. |
| `negative_prompt` | string \| null | no | What was excluded. |
| `provider` | `pollinations` \| `openai` \| `flux` \| `stable_diffusion` \| `comfyui` | yes | Backend that served it. |
| `status` | `pending` \| `processing` \| `completed` \| `failed` | yes | Where the job is in its lifecycle. |
| `quality` | `low` \| `standard` \| `high` | yes | Fidelity requested. |
| `width` | integer | yes | Width in pixels. min `0.0` |
| `height` | integer | yes | Height in pixels. min `0.0` |
| `seed` | integer \| null | no | Seed used, when reported. |
| `image_url` | string \| null | no | Public URL; `null` until the job completes. |
| `error` | string \| null | no | Why it failed, when it did. |
| `generation_time_ms` | integer \| null | no | How long the provider took. |

### Schema: GeocodeRequest

An address to resolve into coordinates.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `address` | string | yes | Address or place name to resolve. min length `2`, max length `500` |
| `country_code` | string \| null | no | ISO 3166-1 alpha-2 code to bias the search towards. |
| `limit` | integer | no | Maximum candidates to return. min `1.0`, max `10.0`, default `1` |

### Schema: HTTPValidationError


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `detail` | array of [`ValidationError`](#schema-validationerror) | no | — |

### Schema: HealthCheck

Aggregate health report for the service and its dependencies.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `status` | `healthy` \| `degraded` \| `unhealthy` | yes | Overall service health status. |
| `app_name` | string | yes | Application name. |
| `version` | string | yes | Application version. |
| `environment` | string | yes | Deployment environment. |
| `uptime_seconds` | number | yes | Seconds elapsed since process startup. |
| `timestamp` | string (date-time) | no | Report generation time. |
| `components` | array of [`ComponentHealth`](#schema-componenthealth) | no | Per-component health reports. |

### Schema: HealthStatus

Aggregate or per-component health state.

One of:

- `healthy`
- `degraded`
- `unhealthy`

### Schema: ImageProvider

Backend that fulfils an image-generation request.

One of:

- `pollinations`
- `openai`
- `flux`
- `stable_diffusion`
- `comfyui`

### Schema: ImageQuality

Fidelity requested from the image-generation provider.

One of:

- `low`
- `standard`
- `high`

### Schema: ImageStatisticsResponse

How many generation jobs an account has run.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `total` | integer | yes | Jobs run. min `0.0` |
| `completed` | integer | yes | Jobs that produced an image. min `0.0` |
| `failed` | integer | yes | Jobs that failed. min `0.0` |
| `providers_available` | array of string | no | Providers this deployment can currently use. |

### Schema: ImageStatus

Lifecycle of an image-generation job.

One of:

- `pending`
- `processing`
- `completed`
- `failed`

### Schema: ListingType

Whether a property is offered for sale or for rent.

One of:

- `sale`
- `rent`

### Schema: LivenessCheck

Minimal liveness payload used by orchestrator probes.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `status` | `healthy` \| `degraded` \| `unhealthy` | no | Always ``healthy`` when the process responds. default `healthy` |
| `timestamp` | string (date-time) | no | Probe time in UTC. |

### Schema: LocationDeletionResult

How many history entries a delete removed.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `deleted` | integer | yes | Number of entries deleted. min `0.0` |

### Schema: LocationHistoryResponse

One recorded location search.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `id` | string (uuid) | yes | Primary identifier of the resource. |
| `created_at` | string (date-time) | yes | Creation time in UTC. |
| `updated_at` | string (date-time) | yes | Last modification time in UTC. |
| `user_id` | string (uuid) | yes | User who issued the search. |
| `conversation_id` | string (uuid) \| null | no | Conversation the search belonged to. |
| `query` | string | yes | What was searched for. |
| `search_type` | string | yes | Category the search was classified into. |
| `latitude` | number \| null | no | Latitude of the search centre. |
| `longitude` | number \| null | no | Longitude of the search centre. |
| `radius_meters` | integer \| null | no | Radius that was searched. |
| `provider` | string \| null | no | Provider that answered. |
| `result_count` | integer | yes | Number of places returned. min `0.0` |
| `duration_ms` | integer | yes | How long the search took. min `0.0` |
| `cached` | boolean | yes | Whether the results came from the cache. |

### Schema: LocationHistoryStats

Aggregate location activity for the signed-in account.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `total` | integer | yes | Total number of recorded location searches. min `0.0` |
| `cached` | integer | yes | How many were served from the cache. min `0.0` |
| `by_category` | object | no | Search count per category. |
| `top_queries` | array of string | no | Most frequently issued searches. |

### Schema: LocationResponse

A resolved place on the map.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `display_name` | string | yes | Full human-readable name of the place. |
| `latitude` | number | yes | Latitude in decimal degrees. |
| `longitude` | number | yes | Longitude in decimal degrees. |
| `address` | string \| null | no | Street address, when known. |
| `city` | string \| null | no | City, town or village. |
| `state` | string \| null | no | State, province or region. |
| `country` | string \| null | no | Country name. |
| `country_code` | string \| null | no | ISO 3166-1 alpha-2 country code. |
| `postal_code` | string \| null | no | Postal or ZIP code. |
| `place_type` | string \| null | no | What kind of feature this is, e.g. `city` or `house`. |
| `osm_url` | string \| null | no | Link to the place on OpenStreetMap. |
| `provider` | string | no | Service that resolved it. default `nominatim` |
| `cached` | boolean | no | Whether it came from the cache. default `False` |

### Schema: LoginRequest

Payload accepted when signing in.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `email` | string | yes | Email address (or username) identifying the account. min length `3`, max length `320` |
| `password` | string (password) | yes | Clear-text password. min length `1`, max length `1024` |

### Schema: LogoutRequest

Payload accepted when signing out.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `refresh_token` | string \| null | no | Refresh token to revoke alongside the access token. |

### Schema: MaintenanceRequest

Which housekeeping jobs to run.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `tasks` | array of `conversations` \| `expired_cache` \| `search_history` \| `logs` \| `temporary_files` \| null | no | Jobs to run. Omit to run all of them. |
| `wait` | boolean | no | Run the jobs before answering instead of scheduling them in the background. Useful from a deployment script that needs the result; the default returns immediately and lets the jobs run after the response has been sent. default `False` |

### Schema: MaintenanceResponse

The outcome of a maintenance run, or its acceptance.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `scheduled` | boolean | yes | Whether the jobs were scheduled rather than awaited. |
| `removed` | integer | no | Total rows and files deleted. default `0` |
| `tasks` | array of [`MaintenanceTaskResult`](#schema-maintenancetaskresult) | no | Per-job results, when the run was awaited. |
| `failed` | array of string | no | Jobs that failed. |

### Schema: MaintenanceTask

Housekeeping jobs run in the background.

One of:

- `conversations`
- `expired_cache`
- `search_history`
- `logs`
- `temporary_files`

### Schema: MaintenanceTaskResult

What one housekeeping job did.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `task` | string | yes | Job identifier. |
| `removed` | integer | yes | Rows or files deleted. |
| `duration_ms` | number | yes | How long the job took. |
| `skipped` | string \| null | no | Why the job did not run, if it did not. |
| `error` | string \| null | no | Error type when the job failed. |

### Schema: MarkedReadResponse

How many entries a bulk read-marking changed.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `updated` | integer | yes | Entries marked as read. min `0.0` |

### Schema: MessageResponse

Public representation of a message.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `id` | string (uuid) | yes | Primary identifier of the resource. |
| `created_at` | string (date-time) | yes | Creation time in UTC. |
| `updated_at` | string (date-time) | yes | Last modification time in UTC. |
| `conversation_id` | string (uuid) | yes | Conversation the message belongs to. |
| `role` | `system` \| `user` \| `assistant` \| `tool` | yes | Author of the message. |
| `content` | string | yes | Message body, as Markdown. |
| `token_count` | integer | yes | Tokens attributed to the message. min `0.0` |
| `model` | string \| null | no | Model that produced it; `null` on a user message. |
| `latency_ms` | integer \| null | no | How long the provider took, in milliseconds. |
| `attachments` | array of [`AttachmentMetadata`](#schema-attachmentmetadata) | no | Files carried by the message. |
| `metadata` | object | no | Structured context about the turn. |
| `edited` | boolean | no | Whether the body has changed since it was written. default `False` |
| `edited_at` | string (date-time) \| null | no | When it was last edited, in UTC. |
| `previous_versions` | array of [`MessageRevision`](#schema-messagerevision) | no | Bodies this message used to carry, oldest first. Editing keeps what was originally said rather than overwriting it. |
| `superseded_by_id` | string (uuid) \| null | no | The reply that replaced this one when it was regenerated. A client shows the newest generation and can offer the earlier attempts behind it. |

### Schema: MessageRevision

A body this message used to carry, before it was edited.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `content` | string | yes | What the message said. |
| `replaced_at` | string | yes | When it was replaced, as an ISO-8601 instant. |

### Schema: MessageRole

Author of a chat message, following the OpenAI-style role model.

One of:

- `system`
- `user`
- `assistant`
- `tool`

### Schema: MessageSearchHit

One message matching a search, with the thread it belongs to.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `message` | [`MessageResponse`](#schema-messageresponse) | yes | The matching message. |
| `conversation_id` | string (uuid) | yes | Thread it belongs to. |
| `conversation_title` | string | yes | Title of that thread. |

### Schema: MetricsResponse

Everything this worker has measured since it started.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `uptime_seconds` | number | yes | Seconds since the process started. |
| `requests` | [`RequestMetrics`](#schema-requestmetrics) | yes | HTTP traffic and timing. |
| `cache` | [`CacheMetrics`](#schema-cachemetrics) | yes | Cache hit and miss counters. |
| `upstreams` | object | no | Call counts and latency per external service: Groq, Tavily, Nominatim and Overpass. |
| `rate_limiting` | object | no | Requests rejected by the limiter and the guard. |
| `streaming` | object | no | Streamed responses, and how many were cancelled. |
| `background_tasks` | object | no | Runs, failures and items handled per maintenance job. |

### Schema: NearbyResponse

The places found around a point.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `category` | `plumber` \| `electrician` \| `mechanic` \| `barber` \| `salon` \| `restaurant` \| `cafe` \| `coffee_shop` \| `hotel` \| `airbnb` \| `hospital` \| `clinic` \| `pharmacy` \| `bank` \| `atm` \| `mosque` \| `church` \| `school` \| `university` \| `shopping_mall` \| `supermarket` \| `property_agency` \| `rental_home` \| `apartment` \| `gym` \| `coworking_space` \| `petrol_station` \| `taxi_service` \| `bus_stop` \| `train_station` \| `airport` \| `police_station` \| `government_office` \| `post_office` \| null | no | Category searched for. |
| `center` | [`Coordinates`](#schema-coordinates) | yes | Point the search was centred on. |
| `radius_meters` | integer | yes | Radius that was searched. |
| `location` | [`LocationResponse`](#schema-locationresponse) \| null | no | What the centre resolves to, when known. |
| `results` | array of [`BusinessResult`](#schema-businessresult) | no | Places found, best first. |
| `total` | integer | yes | How many places were returned. min `0.0` |
| `provider` | string | no | Service that supplied the places. default `overpass` |
| `cached` | boolean | no | Whether the results came from the cache. default `False` |
| `duration_ms` | number | yes | How long the search took. min `0.0` |

### Schema: NearbySearchRequest

A search for places around a point.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `category` | `plumber` \| `electrician` \| `mechanic` \| `barber` \| `salon` \| `restaurant` \| `cafe` \| `coffee_shop` \| `hotel` \| `airbnb` \| `hospital` \| `clinic` \| `pharmacy` \| `bank` \| `atm` \| `mosque` \| `church` \| `school` \| `university` \| `shopping_mall` \| `supermarket` \| `property_agency` \| `rental_home` \| `apartment` \| `gym` \| `coworking_space` \| `petrol_station` \| `taxi_service` \| `bus_stop` \| `train_station` \| `airport` \| `police_station` \| `government_office` \| `post_office` \| null | no | Kind of place to look for. |
| `keyword` | string \| null | no | Free text to match against names, and to infer a category from. |
| `latitude` | number \| null | no | Centre of the search. |
| `longitude` | number \| null | no | Centre of the search. |
| `address` | string \| null | no | Address to geocode and search around. |
| `radius_meters` | integer | no | How far from the centre to search. min `50.0`, max `50000.0`, default `3000` |
| `limit` | integer | no | Maximum places to return. min `1.0`, max `100.0`, default `20` |
| `open_now` | boolean | no | Keep only places whose opening hours say they are open. default `False` |
| `sort_by` | `relevance` \| `distance` \| `rating` \| `name` | no | How to order the results. default `relevance` |
| `save_location` | boolean | no | Remember these coordinates as the user's location for later requests. default `True` |

### Schema: NotificationCategory

Broad grouping used to filter a user's notification feed.

One of:

- `chat`
- `search`
- `property`
- `support`
- `account`
- `system`
- `image`

### Schema: NotificationPriority

How prominently a notification should be surfaced.

One of:

- `low`
- `normal`
- `high`
- `critical`

### Schema: NotificationResponse

One entry in a user's feed.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `id` | string (uuid) | yes | Primary identifier of the resource. |
| `created_at` | string (date-time) | yes | Creation time in UTC. |
| `updated_at` | string (date-time) | yes | Last modification time in UTC. |
| `type` | `chat_completed` \| `chat_failed` \| `search_completed` \| `property_visit_scheduled` \| `visit_cancelled` \| `support_ticket_created` \| `support_ticket_updated` \| `complaint_created` \| `refund_requested` \| `refund_approved` \| `refund_rejected` \| `account_updated` \| `password_changed` \| `avatar_updated` \| `theme_changed` \| `accent_changed` \| `image_generated` \| `system_announcement` \| `ai_error` \| `web_search_error` \| `nearby_search_error` | yes | The event being reported. |
| `category` | `chat` \| `search` \| `property` \| `support` \| `account` \| `system` \| `image` | yes | Grouping used to filter the feed. |
| `priority` | `low` \| `normal` \| `high` \| `critical` | yes | How prominently to surface it. |
| `title` | string | yes | Short headline. |
| `message` | string | yes | Body text. |
| `icon` | string \| null | no | Icon identifier to render. |
| `read` | boolean | yes | Whether the user has seen it. |
| `read_at` | string (date-time) \| null | no | When it was read, in UTC. |
| `action_url` | string \| null | no | Where to navigate when the entry is clicked. |
| `metadata` | object | no | Structured context about the event. |

### Schema: NotificationType

The specific event a notification reports.

One of:

- `chat_completed`
- `chat_failed`
- `search_completed`
- `property_visit_scheduled`
- `visit_cancelled`
- `support_ticket_created`
- `support_ticket_updated`
- `complaint_created`
- `refund_requested`
- `refund_approved`
- `refund_rejected`
- `account_updated`
- `password_changed`
- `avatar_updated`
- `theme_changed`
- `accent_changed`
- `image_generated`
- `system_announcement`
- `ai_error`
- `web_search_error`
- `nearby_search_error`

### Schema: OnboardingStatus

Whether the first-run flow still needs to be shown.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `completed` | boolean | yes | Once `true`, the flow is never shown again for this account. |
| `steps` | array of [`OnboardingStep`](#schema-onboardingstep) | yes | The steps a client walks through. |

### Schema: OnboardingStep

One step in the first-run flow.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `key` | string | yes | Stable identifier of the step. |
| `title` | string | yes | Heading shown to the user. |
| `description` | string | yes | What the step asks for. |

### Schema: OpeningHours

What a place's opening hours say.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `raw` | string | yes | The `opening_hours` value exactly as tagged. |
| `open_now` | boolean \| null | no | Whether it is open now, when that could be determined. |

### Schema: OperationResult

Result of an action that has no resource to return.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `detail` | string | yes | Human-readable description of what happened. |

### Schema: OtpIssued

Confirmation that a code was sent, and its lifetime.

The code itself is **not** here, in any environment. A field that carries it in development is a field somebody eventually reads in production.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `email` | string | yes | Address the code was sent to, partly masked. |
| `purpose` | `email_verification` | yes | Which flow this code completes. |
| `expires_in` | integer | yes | Seconds until the code stops working. |
| `resend_after` | integer | yes | Seconds a caller must wait before requesting another code. |
| `delivery_pending` | boolean | no | Always true: the message is handed to a background task, so a successful response means the code was issued and queued, not that it has landed in the mailbox yet. |

### Schema: OtpPurpose

What presenting a one-time code authorises.

One of:

| Value |
| --- |
| `email_verification` |

### Schema: OtpVerifyRequest

A code as the user typed it.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `code` | string | yes | The 6-digit code from the email. Spaces and dashes are stripped before validation, so a code pasted out of a mail client as `048 213` is accepted. min length `6`, max length `12` |

### Schema: PasswordChangeResult

Outcome of changing or resetting a password.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `detail` | string | yes | Human-readable description of what happened. |
| `sessions_revoked` | integer | yes | How many other sessions were ended. Changing a password signs every other device out, so a compromised refresh token stops working. min `0.0` |

### Schema: PasswordResetIssued

Outcome of a password-reset request.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `email_sent` | boolean | yes | Always `true`: a reset link is sent when the address is registered. |
| `expires_in` | integer | yes | Reset-token lifetime in seconds. |
| `reset_token` | string \| null | no | The reset token itself; returned only in non-production environments. |

### Schema: PlaceCategory

A kind of place a user can search for nearby.

One of:

- `plumber`
- `electrician`
- `mechanic`
- `barber`
- `salon`
- `restaurant`
- `cafe`
- `coffee_shop`
- `hotel`
- `airbnb`
- `hospital`
- `clinic`
- `pharmacy`
- `bank`
- `atm`
- `mosque`
- `church`
- `school`
- `university`
- `shopping_mall`
- `supermarket`
- `property_agency`
- `rental_home`
- `apartment`
- `gym`
- `coworking_space`
- `petrol_station`
- `taxi_service`
- `bus_stop`
- `train_station`
- `airport`
- `police_station`
- `government_office`
- `post_office`

### Schema: PlaceIntent

Whether a message is asking for somewhere to go.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `needs_places` | boolean | yes | Whether the message wants a nearby place. |
| `category` | `plumber` \| `electrician` \| `mechanic` \| `barber` \| `salon` \| `restaurant` \| `cafe` \| `coffee_shop` \| `hotel` \| `airbnb` \| `hospital` \| `clinic` \| `pharmacy` \| `bank` \| `atm` \| `mosque` \| `church` \| `school` \| `university` \| `shopping_mall` \| `supermarket` \| `property_agency` \| `rental_home` \| `apartment` \| `gym` \| `coworking_space` \| `petrol_station` \| `taxi_service` \| `bus_stop` \| `train_station` \| `airport` \| `police_station` \| `government_office` \| `post_office` \| null | no | Category the message points at. |
| `keyword` | string \| null | no | Free text to match names against. |
| `radius_meters` | integer \| null | no | Radius the message implies. |
| `reason` | string | yes | Short explanation of the decision. |
| `confidence` | number | no | Classifier confidence. min `0.0`, max `1.0`, default `0.0` |
| `decided_by` | `rule` \| `model` \| `override` | yes | Whether a rule, the classifier, or the caller decided. |

### Schema: PlaceSearchRequest

A free-text place search, optionally biased around a point.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `query` | string | yes | What to look for. min length `2`, max length `500` |
| `latitude` | number \| null | no | Bias results near this point. |
| `longitude` | number \| null | no | Bias results near this point. |
| `country_code` | string \| null | no | Restrict to a country. |
| `limit` | integer | no | Maximum results to return. min `1.0`, max `20.0`, default `5` |

### Schema: PlaceSortOrder

How a list of nearby places is ordered.

One of:

- `relevance`
- `distance`
- `rating`
- `name`

### Schema: PlatformStatistics

The size of the platform and the load on this worker.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `users` | [`UserStatistics`](#schema-userstatistics) | yes | Account counts by status. |
| `conversations` | integer | yes | Conversations stored. min `0.0` |
| `messages` | integer | yes | Messages stored. min `0.0` |
| `searches` | integer | yes | Search-history entries stored. min `0.0` |
| `favorites` | integer | yes | Bookmarks stored. min `0.0` |
| `requests` | integer | yes | Requests this worker has handled since startup. min `0.0` |
| `cache` | object | no | Cache hit and miss counters for this worker. |
| `uptime_seconds` | number | yes | Seconds since this worker started. min `0.0` |

### Schema: ProfileImageResponse

The outcome of a profile-picture upload.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `profile_picture_url` | string | yes | Public URL of the stored image. |
| `content_type` | string | yes | Format the image was identified as. |
| `size_bytes` | integer | yes | Size of the stored image in bytes. min `0.0` |
| `uploaded_at` | string (date-time) | yes | When the image was stored, in UTC. |

### Schema: PropertyEnquiryRequest

A question about a listing, for whoever is selling it.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `message` | string | yes | The enquiry itself. min length `10`, max length `5000` |
| `contact_email` | string (email) \| null | no | Where the reply should go. Defaults to the signed-in account's address; supply one to be replied to somewhere else. |
| `name` | string \| null | no | Name to introduce the sender by. |

### Schema: PropertyFacets

The values the catalogue can be filtered by.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `cities` | array of string | yes | Cities holding available listings. |
| `areas` | array of string | yes | Neighbourhoods holding available listings. |
| `property_types` | array of string | yes | Physical kinds available. |
| `listing_types` | array of string | yes | Sale and rent. |
| `min_price` | string \| null | no | Cheapest available listing. |
| `max_price` | string \| null | no | Dearest available listing. |
| `counts_by_city` | object | no | Available listings per city. |

### Schema: PropertyFilters

The criteria a catalogue search may be narrowed by.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `query` | string \| null | no | Free-text term. |
| `city` | string \| null | no | City to search in. |
| `area` | string \| null | no | Neighbourhood, matched as a prefix. |
| `property_types` | array of `apartment` \| `house` \| `villa` \| `plot` \| `office` \| `shop` \| `warehouse` \| null | no | Restrict to these physical kinds. |
| `listing_type` | `sale` \| `rent` \| null | no | Restrict to sale or rent listings. |
| `status` | `available` \| `reserved` \| `sold` \| `rented` \| `off_market` \| null | no | Availability to filter on. Send `null` to include every state. default `available` |
| `min_price` | number \| string \| null | no | Lowest acceptable price. |
| `max_price` | number \| string \| null | no | Highest acceptable price. |
| `min_bedrooms` | integer \| null | no | Fewest acceptable bedrooms. |
| `max_bedrooms` | integer \| null | no | Most acceptable bedrooms. |
| `min_bathrooms` | integer \| null | no | Fewest acceptable bathrooms. |
| `min_area_sqft` | integer \| null | no | Smallest covered area. |
| `max_area_sqft` | integer \| null | no | Largest covered area. |

### Schema: PropertyRecommendation

A recommended listing, with why it was chosen.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `property` | [`PropertySummary`](#schema-propertysummary) | yes | The recommended listing. |
| `score` | number | yes | How well it matches, from 0 to 1. min `0.0`, max `1.0` |
| `reasons` | array of string | no | Why it scored well, in plain language. |

### Schema: PropertyResponse

A listing in full.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `id` | string (uuid) | yes | Primary identifier of the resource. |
| `created_at` | string (date-time) | yes | Creation time in UTC. |
| `updated_at` | string (date-time) | yes | Last modification time in UTC. |
| `title` | string | yes | Headline of the listing. |
| `description` | string | yes | Long-form description. |
| `city` | string | yes | City the property is in. |
| `area` | string | yes | Neighbourhood within the city. |
| `address` | string | yes | Street address. |
| `property_type` | `apartment` \| `house` \| `villa` \| `plot` \| `office` \| `shop` \| `warehouse` | yes | Physical kind of the property. |
| `listing_type` | `sale` \| `rent` | yes | Whether it is for sale or for rent. |
| `status` | `available` \| `reserved` \| `sold` \| `rented` \| `off_market` | yes | Availability of the property. |
| `price` | string | yes | Sale price, or monthly rent for a rental. pattern `^(?!^[-+.]*$)[+-]?0*\d*\.?\d*$` |
| `currency` | string | yes | ISO 4217 currency code. |
| `bedrooms` | integer \| null | no | Bedrooms, where applicable. |
| `bathrooms` | integer \| null | no | Bathrooms, where applicable. |
| `area_sqft` | integer | yes | Covered area in square feet. |
| `parking_spaces` | integer | yes | Dedicated parking spaces. |
| `furnished` | `unfurnished` \| `semi_furnished` \| `furnished` | yes | How much furniture is included. |
| `amenities` | object | no | Utility and amenity flags. |
| `latitude` | string \| null | no | Latitude in decimal degrees. |
| `longitude` | string \| null | no | Longitude in decimal degrees. |
| `thumbnail` | string \| null | no | URL of the lead photograph, or `null` when the listing has none yet. Derived from the property's images — the one marked primary. |
| `gallery` | array of string | no | URLs of the remaining photographs, in gallery order. Empty until images are uploaded. |
| `images` | array of [`PropertyImageResponse`](#schema-propertyimageresponse) | no | The same photographs in full, carrying the identifiers needed to reorder or delete one. `thumbnail` and `gallery` are the URL-only view of this list. |
| `nearby_landmarks` | array of string | no | Notable places around the property. |
| `owner_name` | string \| null | no | Owner or listing agent. |
| `owner_phone` | string \| null | no | Contact number. |

### Schema: PropertyImageResponse

One photograph attached to a listing.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `id` | string (uuid) | yes | Primary identifier of the resource. |
| `created_at` | string (date-time) | yes | Creation time in UTC. |
| `updated_at` | string (date-time) | yes | Last modification time in UTC. |
| `property_id` | string (uuid) | yes | Listing the photograph belongs to. |
| `url` | string | yes | Where the photograph is served from. |
| `storage_key` | string | yes | Backend-agnostic key the file is stored under. Persist this rather than `url`: a change of storage backend invalidates a URL but not a key. |
| `is_primary` | boolean | yes | Whether this is the listing's lead image. |
| `sort_order` | integer | yes | Position within the gallery; lower sorts first. |
| `content_type` | string | yes | Format identified from the file's bytes. |
| `size_bytes` | integer | yes | Size of the stored file. |
| `original_filename` | string \| null | no | Name the uploaded file had, kept for display. |
| `alt_text` | string \| null | no | Short description of what the photograph shows. |

### Schema: PropertyImageUpdate

Changes accepted against an existing photograph. At least one field must be supplied; an empty body is a `422`.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `is_primary` | boolean \| null | no | Promote this photograph to the lead image, demoting whichever held the slot. The file is relocated to match. |
| `sort_order` | integer \| null | no | New position within the gallery. min `0` |
| `alt_text` | string \| null | no | Replacement description of what the photograph shows. max length `255` |

### Schema: PropertyStatus

Availability of a listed property.

One of:

- `available`
- `reserved`
- `sold`
- `rented`
- `off_market`

### Schema: PropertySummary

A listing as it appears in a result list.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `id` | string (uuid) | yes | Primary identifier of the listing. |
| `title` | string | yes | Headline of the listing. |
| `city` | string | yes | City the property is in. |
| `area` | string | yes | Neighbourhood within the city. |
| `property_type` | `apartment` \| `house` \| `villa` \| `plot` \| `office` \| `shop` \| `warehouse` | yes | Physical kind of the property. |
| `listing_type` | `sale` \| `rent` | yes | Whether it is for sale or for rent. |
| `status` | `available` \| `reserved` \| `sold` \| `rented` \| `off_market` | yes | Availability of the property. |
| `price` | string | yes | Sale price, or monthly rent for a rental. pattern `^(?!^[-+.]*$)[+-]?0*\d*\.?\d*$` |
| `currency` | string | no | ISO 4217 currency code. default `PKR` |
| `bedrooms` | integer \| null | no | Bedrooms, where applicable. |
| `bathrooms` | integer \| null | no | Bathrooms, where applicable. |
| `area_sqft` | integer | yes | Covered area in square feet. |
| `thumbnail` | string \| null | no | URL of the lead image. |

### Schema: PropertyType

Physical kind of a listed property.

One of:

- `apartment`
- `house`
- `villa`
- `plot`
- `office`
- `shop`
- `warehouse`

### Schema: PublicUserResponse

What one user may see about another.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `username` | string | yes | Public handle. |
| `display_name` | string | yes | Best available human-readable name. |
| `bio` | string \| null | no | Short self-description. |
| `profile_picture_url` | string \| null | no | Public URL of the profile picture. |
| `country` | string \| null | no | ISO 3166-1 alpha-2 country code. |
| `city` | string \| null | no | City of residence. |
| `member_since` | string (date-time) | yes | When the account was created, in UTC. |

### Schema: RecommendationRequest

What a customer is looking for, in their own terms.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `message` | string \| null | no | What the customer said, in their own words. Preferences are read out of it and merged with any given explicitly below. |
| `city` | string \| null | no | Preferred city. |
| `areas` | array of string \| null | no | Preferred neighbourhoods. |
| `budget` | number \| string \| null | no | What they can spend. |
| `listing_type` | `sale` \| `rent` \| null | no | Whether they are buying or renting. |
| `property_types` | array of `apartment` \| `house` \| `villa` \| `plot` \| `office` \| `shop` \| `warehouse` \| null | no | Kinds they are interested in. |
| `bedrooms` | integer \| null | no | Bedrooms wanted. |
| `bathrooms` | integer \| null | no | Bathrooms wanted. |
| `limit` | integer | no | Largest number of recommendations to return. min `1.0`, max `25.0`, default `5` |

### Schema: RefreshTokenRequest

Payload accepted when exchanging a refresh token for a new pair.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `refresh_token` | string | yes | A valid refresh token. min length `1` |

### Schema: RefundCreate

Payload accepted when requesting a refund.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `amount` | number \| string | yes | Amount asked for. |
| `currency` | string | no | ISO 4217 currency code. min length `3`, max length `3`, default `PKR` |
| `reason` | string | yes | Why the refund is being asked for. min length `10`, max length `5000` |
| `ticket_id` | string (uuid) \| null | no | Attach to an existing ticket instead of raising one. |

### Schema: RefundResponse

A refund request.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `id` | string (uuid) | yes | Primary identifier of the resource. |
| `created_at` | string (date-time) | yes | Creation time in UTC. |
| `updated_at` | string (date-time) | yes | Last modification time in UTC. |
| `ticket_id` | string (uuid) | yes | Ticket tracking this request. |
| `amount` | string | yes | Amount asked for. pattern `^(?!^[-+.]*$)[+-]?0*\d*\.?\d*$` |
| `currency` | string | yes | ISO 4217 currency code. |
| `reason` | string | yes | Why it was asked for. |
| `status` | `pending` \| `approved` \| `rejected` \| `processing` \| `completed` | yes | Where it is in the workflow. |
| `decision_note` | string \| null | no | Explanation of the decision. |
| `processed_at` | string (date-time) \| null | no | When it settled, UTC. |

### Schema: RefundStatus

Lifecycle of a refund request.

One of:

- `pending`
- `approved`
- `rejected`
- `processing`
- `completed`

### Schema: RefundSummary

An account's refund position.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `pending` | integer | yes | Requests still awaiting a decision. min `0.0` |
| `outstanding_amount` | string | yes | Value not yet paid back. pattern `^(?!^[-+.]*$)[+-]?0*\d*\.?\d*$` |
| `currency` | string | yes | ISO 4217 currency code. |

### Schema: RegenerateRequest

Payload accepted when asking for a different reply.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `model` | string \| null | no | Model override for the new reply. |
| `temperature` | number \| null | no | Sampling temperature. Raise it to get a genuinely different answer; at zero the model will mostly repeat itself. |
| `max_tokens` | integer \| null | no | Cap on the new reply's length. |

### Schema: RegisterRequest

Payload accepted when creating an account.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `email` | string (email) | yes | Email address, stored lower-cased. max length `320` |
| `username` | string | yes | Unique handle: letters, digits, dot, dash and underscore. min length `3`, max length `50` |
| `password` | string (password) | yes | Plaintext password; hashed before storage. min length `8`, max length `128` |
| `full_name` | string \| null | no | Optional display name. |

### Schema: RenameConversationRequest

A new title for a conversation.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `title` | string | yes | The new title. min length `1`, max length `255` |

### Schema: RequestMetrics

HTTP traffic seen by this worker since it started.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `total` | integer | yes | Requests handled. |
| `per_second` | number | yes | Mean requests per second since startup. |
| `client_errors` | integer | yes | Responses in the 4xx range. |
| `server_errors` | integer | yes | Responses in the 5xx range. |
| `by_status_class` | object | no | Counts per status class, such as `2xx`. |
| `slow` | integer | yes | Requests at or above the slow threshold. |
| `duration` | object | no | Count, mean, p50/p95/p99 and maximum, in milliseconds. |
| `slowest_recent` | array of object | no | The most recent slow requests, newest first. |
| `endpoints` | object | no | Per-route counters, busiest first. |

### Schema: ResetPasswordRequest

Payload accepted when completing a password reset.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `token` | string | yes | Reset token issued by `forgot-password`. min length `1` |
| `new_password` | string (password) | yes | Plaintext password; hashed before storage. min length `8`, max length `128` |

### Schema: ReverseGeocodeRequest

Coordinates to resolve into an address.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `latitude` | number | yes | Latitude in decimal degrees. min `-90.0`, max `90.0` |
| `longitude` | number | yes | Longitude in decimal degrees. min `-180.0`, max `180.0` |

### Schema: SearchDecision

Why the assistant did, or did not, search the web.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `needs_search` | boolean | yes | Whether the message required live information. |
| `category` | `web` \| `news` \| `technology` \| `programming` \| `company` \| `product` \| `medical` \| `education` \| `travel` \| `finance` \| `sports` \| `science` \| `chat` \| `map` \| `business` \| `property` \| `hotel` \| `restaurant` \| `plumber` \| `electrician` \| `other` | no | Topic the query was classified into. default `web` |
| `query` | string | yes | The query that was, or would have been, searched. |
| `reason` | string | yes | Short explanation of the decision. |
| `confidence` | number | no | How sure the classifier was. min `0.0`, max `1.0`, default `0.0` |
| `decided_by` | `rule` \| `model` \| `override` | yes | Whether a rule, the classifier, or the caller decided. |

### Schema: SearchDeletionResult

How many history entries a delete removed.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `deleted` | integer | yes | Number of entries deleted. min `0.0` |

### Schema: SearchHistoryResponse

One recorded search.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `id` | string (uuid) | yes | Primary identifier of the resource. |
| `created_at` | string (date-time) | yes | Creation time in UTC. |
| `updated_at` | string (date-time) | yes | Last modification time in UTC. |
| `user_id` | string (uuid) | yes | User who issued the query. |
| `conversation_id` | string (uuid) \| null | no | Conversation the search belonged to. |
| `query` | string | yes | The query that was searched. |
| `search_type` | `web` \| `news` \| `technology` \| `programming` \| `company` \| `product` \| `medical` \| `education` \| `travel` \| `finance` \| `sports` \| `science` \| `chat` \| `map` \| `business` \| `property` \| `hotel` \| `restaurant` \| `plumber` \| `electrician` \| `other` | yes | Category the query was classified into. |
| `provider` | string \| null | no | Provider that answered. |
| `result_count` | integer | yes | Number of sources kept after ranking. min `0.0` |
| `duration_ms` | integer | yes | How long the search took, in milliseconds. min `0.0` |
| `cached` | boolean | yes | Whether the results came from the cache. |

### Schema: SearchHistoryStats

Aggregate search activity for the signed-in account.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `total` | integer | yes | Total number of recorded searches. min `0.0` |
| `cached` | integer | yes | How many were served from the cache. min `0.0` |
| `by_type` | object | no | Search count per category. |
| `top_queries` | array of string | no | Most frequently issued queries. |

### Schema: SearchRequest

A message that may or may not need the web to answer.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `message` | string | yes | The user's message. min length `1`, max length `500` |
| `conversation_id` | string (uuid) \| null | no | Conversation to continue; omit to start a new one. |
| `force_search` | boolean | no | Search without asking the classifier first. default `False` |
| `search_enabled` | boolean | no | Set to `false` to answer without ever searching. default `True` |
| `places_enabled` | boolean | no | Set to `false` to answer without ever looking for nearby places. default `True` |
| `latitude` | number \| null | no | Where the user is, for nearby searches. |
| `longitude` | number \| null | no | Where the user is, for nearby searches. |
| `category` | `web` \| `news` \| `technology` \| `programming` \| `company` \| `product` \| `medical` \| `education` \| `travel` \| `finance` \| `sports` \| `science` \| `chat` \| `map` \| `business` \| `property` \| `hotel` \| `restaurant` \| `plumber` \| `electrician` \| `other` \| null | no | Force a topical category instead of classifying one. |
| `max_results` | integer \| null | no | Number of sources to retrieve. |
| `model` | string \| null | no | Model override for the answer. |

### Schema: SearchResponse

A grounded answer, with the sources it was written from.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `conversation_id` | string (uuid) | yes | Conversation the exchange belongs to. |
| `title` | string | yes | Current conversation title. |
| `answer` | string | yes | The assistant's answer, with a `Sources:` list when searched. |
| `message` | [`MessageResponse`](#schema-messageresponse) | yes | The stored assistant reply. |
| `user_message` | [`MessageResponse`](#schema-messageresponse) | yes | The stored user message. |
| `decision` | [`SearchDecision`](#schema-searchdecision) | yes | Why the web was, or was not, consulted. |
| `results` | array of [`SearchResult`](#schema-searchresult) | no | Ranked sources the answer drew on. |
| `provider` | string \| null | no | Search provider that supplied the sources. |
| `cached` | boolean | no | Whether the sources came from the cache. default `False` |
| `search_duration_ms` | number | no | Time spent searching, in milliseconds. min `0.0`, default `0.0` |
| `model` | string | yes | Model that produced the answer. |
| `usage` | [`TokenUsageResponse`](#schema-tokenusageresponse) | yes | Tokens consumed by the answer. |
| `latency_ms` | number | yes | Total time to produce the answer. min `0.0` |
| `created` | boolean | yes | Whether this request started a new conversation. |
| `place_intent` | [`PlaceIntent`](#schema-placeintent) \| null | no | Whether the message asked for a nearby place. |
| `places` | array of [`BusinessResult`](#schema-businessresult) | no | Nearby places the answer drew on. |
| `center` | [`Coordinates`](#schema-coordinates) \| null | no | Point the nearby search was centred on. |
| `location_required` | boolean | no | `true` when the message needs a nearby place but no location is known; the client should ask for one and retry with coordinates. default `False` |

### Schema: SearchResult

One source the answer may draw on.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `title` | string | yes | Title of the page. |
| `url` | string | yes | Canonical URL of the page. |
| `domain` | string | yes | Host the page was published on. |
| `snippet` | string | no | Extract of the page relevant to the query. default `` |
| `published_at` | string (date-time) \| null | no | Publication time in UTC, when the provider reports one. |
| `relevance` | number | no | Provider's relevance score. min `0.0`, max `1.0`, default `0.0` |
| `freshness` | number | no | How recent the page is, scored 0-1. min `0.0`, max `1.0`, default `0.0` |
| `authority` | number | no | Reputation of the domain, scored 0-1. min `0.0`, max `1.0`, default `0.0` |
| `rank_score` | number | no | Blended score the ordering is based on. min `0.0`, max `1.0`, default `0.0` |
| `provider` | string | no | Provider that returned the result. default `tavily` |

### Schema: SearchType

Kind of search recorded in a user's history.

One of:

- `web`
- `news`
- `technology`
- `programming`
- `company`
- `product`
- `medical`
- `education`
- `travel`
- `finance`
- `sports`
- `science`
- `chat`
- `map`
- `business`
- `property`
- `hotel`
- `restaurant`
- `plumber`
- `electrician`
- `other`

### Schema: SearchUsageSummary

How much the user has searched.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `total` | integer | yes | Searches recorded. min `0.0` |
| `web` | integer | yes | Web searches. min `0.0` |
| `map` | integer | yes | Nearby and map searches. min `0.0` |
| `cached` | integer | yes | Searches answered from the cache. min `0.0` |
| `cache_hit_rate` | number | yes | Share of the user's searches that avoided an upstream call. min `0.0`, max `1.0` |
| `by_type` | object | no | Counts per search type. |

### Schema: ServiceInfo

Root endpoint payload describing the service and its entrypoints.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `app_name` | string | yes | Application name. |
| `version` | string | yes | Application version. |
| `environment` | string | yes | Deployment environment. |
| `description` | string | yes | Short service description. |
| `docs_url` | string \| null | no | Swagger UI path, if enabled. |
| `health_url` | string | yes | Path of the aggregate health endpoint. |

### Schema: SessionResponse

One live sign-in session.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `id` | string (uuid) | yes | Session identifier. |
| `user_agent` | string \| null | no | Client that opened it. |
| `created_at` | string (date-time) | yes | When it was opened, in UTC. |
| `expires_at` | string (date-time) | yes | When it expires, in UTC. |

### Schema: SettingsResponse

Every preference an account holds.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `theme` | `light` \| `dark` \| `system` | yes | Colour scheme. |
| `accent_color` | string | yes | Interface accent colour. |
| `language` | string | yes | Preferred BCP 47 language tag. |
| `timezone` | string | yes | IANA timezone name. |
| `sidebar_collapsed` | boolean | yes | Whether the sidebar starts collapsed. |
| `animations_enabled` | boolean | yes | Whether transitions are animated. |
| `notifications_enabled` | boolean | yes | Whether notifications are delivered. |
| `sound_enabled` | boolean | yes | Whether notifications play a sound. |
| `image_quality` | `low` \| `standard` \| `high` | yes | Fidelity requested for generated images. |
| `search_radius_meters` | integer | yes | Default radius for a nearby search. |
| `ai_model` | string \| null | no | Preferred chat model; `null` follows the deployment default. |

### Schema: SortOrder

Direction applied to a sort field.

One of:

- `asc`
- `desc`

### Schema: SystemHealthReport

A deep health report covering dependencies and runtime pressure.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `status` | string | yes | Aggregate status: `healthy`, `degraded` or `unhealthy`. |
| `version` | string | yes | Application version. |
| `environment` | string | yes | Deployment environment. |
| `uptime_seconds` | number | yes | Seconds since the process started. |
| `components` | array of object | no | Per-component health, including latency. |
| `database` | object | no | Connection-pool usage and latency. |
| `redis` | object | no | Connection-pool usage, latency and reconnect count. |
| `upstreams` | object | no | Latency and failure counts per external service. |
| `requests` | object | no | Throughput, error counts and slow-request totals. |
| `cache` | object | no | Cache hit and miss rates. |
| `http` | object | no | Outbound HTTP pool and timeout policy. |

### Schema: Theme

Colour scheme a user has selected for the interface.

One of:

- `light`
- `dark`
- `system`

### Schema: TicketCategory

Subject area a support ticket belongs to.

One of:

- `booking_issue`
- `payment_issue`
- `property_issue`
- `refund`
- `complaint`
- `technical_issue`
- `other`

### Schema: TicketCreate

Payload accepted when raising a support ticket.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `category` | `booking_issue` \| `payment_issue` \| `property_issue` \| `refund` \| `complaint` \| `technical_issue` \| `other` | yes | Subject area of the ticket. |
| `subject` | string | yes | One-line summary. min length `3`, max length `255` |
| `description` | string | yes | Full description of the problem. min length `10`, max length `5000` |
| `priority` | `low` \| `normal` \| `high` \| `urgent` \| null | no | Explicit priority. Omit to let the category decide, which raises payment and refund tickets above normal automatically. |

### Schema: TicketPriority

How urgently a ticket needs attention.

One of:

- `low`
- `normal`
- `high`
- `urgent`

### Schema: TicketReplyCreate

A message added to a support ticket.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `body` | string | yes | What to say. min length `1`, max length `5000` |
| `is_internal` | boolean | no | Mark the reply as an agent-only note, never shown to the customer and never emailed. Only support staff may set this; a customer who does is refused rather than having it quietly ignored. default `False` |

### Schema: TicketReplyResponse

One message on a ticket.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `id` | string (uuid) | yes | Primary identifier of the resource. |
| `created_at` | string (date-time) | yes | Creation time in UTC. |
| `updated_at` | string (date-time) | yes | Last modification time in UTC. |
| `ticket_id` | string (uuid) | yes | Ticket this belongs to. |
| `author_id` | string (uuid) \| null | no | Who wrote it. |
| `body` | string | yes | What they wrote. |
| `is_staff_reply` | boolean | yes | Whether a support agent wrote it. |
| `is_internal` | boolean | yes | Whether it is an agent-only note. |

### Schema: TicketResponse

A raised support ticket.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `id` | string (uuid) | yes | Primary identifier of the resource. |
| `created_at` | string (date-time) | yes | Creation time in UTC. |
| `updated_at` | string (date-time) | yes | Last modification time in UTC. |
| `ticket_number` | string | yes | Reference to quote, e.g. `QRY-8F3A21`. |
| `category` | `booking_issue` \| `payment_issue` \| `property_issue` \| `refund` \| `complaint` \| `technical_issue` \| `other` | yes | Subject area. |
| `priority` | `low` \| `normal` \| `high` \| `urgent` | yes | How urgently it needs attention. |
| `status` | `open` \| `pending` \| `resolved` \| `closed` | yes | Where it is in its lifecycle. |
| `subject` | string | yes | One-line summary. |
| `description` | string | yes | Full description. |
| `assigned_to` | string \| null | no | Agent handling it. |
| `escalated` | boolean | yes | Whether it has been passed to a human. |
| `resolved_at` | string (date-time) \| null | no | When it was closed, UTC. |

### Schema: TicketStatus

Lifecycle of a support ticket.

One of:

- `open`
- `pending`
- `resolved`
- `closed`

### Schema: TokenResponse

A freshly issued token pair.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `access_token` | string | yes | Short-lived token for the `Authorization` header. |
| `refresh_token` | string | yes | Long-lived token used to obtain a new pair. |
| `token_type` | string | no | Authorization scheme to use. default `bearer` |
| `expires_in` | integer | yes | Access-token lifetime in seconds. |
| `refresh_expires_in` | integer | yes | Refresh-token lifetime in seconds. |

### Schema: TokenUsageResponse

Tokens consumed by one exchange, or accumulated by a conversation.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `prompt_tokens` | integer | yes | Tokens consumed by the prompt. min `0.0` |
| `completion_tokens` | integer | yes | Tokens produced by the model. min `0.0` |
| `total_tokens` | integer | yes | Sum of both. min `0.0` |
| `estimated` | boolean | no | `true` when the provider reported no usage and it was approximated. default `False` |

### Schema: UnreadCountResponse

How many entries a user has not seen.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `unread` | integer | yes | Total unread entries. min `0.0` |
| `by_category` | object | no | Unread entries in each grouping. |

### Schema: UpdateFavoriteRequest

Partial update of a bookmark's title or stored payload.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `title` | string \| null | no | — |
| `item_metadata` | object \| null | no | Provider payload kept alongside the bookmark. |

### Schema: UpdateSettingsRequest

Partial preference update; omitted fields are left untouched.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `theme` | `light` \| `dark` \| `system` \| null | no | Colour scheme. |
| `accent_color` | string \| null | no | Accent colour. |
| `language` | string \| null | no | Preferred language tag. |
| `timezone` | string \| null | no | IANA timezone name. |
| `sidebar_collapsed` | boolean \| null | no | Whether the sidebar starts collapsed. |
| `animations_enabled` | boolean \| null | no | Whether transitions are animated. |
| `notifications_enabled` | boolean \| null | no | Whether notifications are delivered. |
| `sound_enabled` | boolean \| null | no | Whether notifications play a sound. |
| `image_quality` | `low` \| `standard` \| `high` \| null | no | Fidelity requested for generated images. |
| `search_radius_meters` | integer \| null | no | Default radius for a nearby search, in metres. |
| `ai_model` | string \| null | no | Preferred chat model. |

### Schema: UpdateUserRequest

Partial profile update; omitted fields are left untouched.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `first_name` | string \| null | no | Given name. |
| `last_name` | string \| null | no | Family name. |
| `bio` | string \| null | no | Short self-description. |
| `country` | string \| null | no | ISO 3166-1 alpha-2 country code. |
| `city` | string \| null | no | City of residence. |
| `timezone` | string \| null | no | IANA timezone name. |
| `language` | string \| null | no | Preferred language tag. |
| `username` | string \| null | no | New unique handle. |
| `email` | string (email) \| null | no | New unique email address. |

### Schema: UploadResponse

A file that was accepted and stored.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `key` | string | yes | Storage key. Persist this rather than the URL — a change of storage backend invalidates a URL but not a key. |
| `url` | string | yes | Public URL of the stored file. |
| `filename` | string | yes | The name you sent, sanitised. Never used as the stored path. |
| `content_type` | string | yes | Format identified from the file's **bytes**, not from what was declared. |
| `size_bytes` | integer | yes | Size of the stored file. min `0.0` |

### Schema: UsageSummaryResponse

What an account has consumed from the AI provider.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `prompt_tokens` | integer | yes | Tokens consumed by prompts. min `0.0` |
| `completion_tokens` | integer | yes | Tokens produced by the model. min `0.0` |
| `total_tokens` | integer | yes | Both combined. min `0.0` |
| `requests` | integer | yes | Completions run. min `0.0` |
| `estimated_cost` | number | yes | Estimated cost in USD. min `0.0` |
| `by_model` | object | no | Total tokens per model, heaviest first. |

### Schema: UserLocation

The location the backend currently associates with a user.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `latitude` | number \| null | no | Latitude in decimal degrees. |
| `longitude` | number \| null | no | Longitude in decimal degrees. |
| `updated_at` | string (date-time) \| null | no | When the location was last recorded, in UTC. |
| `city` | string \| null | no | City from the user's profile. |
| `country` | string \| null | no | Country from the user's profile. |

### Schema: UserResponse

A full account, returned to its owner or to an administrator.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `id` | string (uuid) | yes | Primary identifier of the resource. |
| `created_at` | string (date-time) | yes | Creation time in UTC. |
| `updated_at` | string (date-time) | yes | Last modification time in UTC. |
| `email` | string (email) | yes | Email address, stored lower-cased. max length `320` |
| `username` | string | yes | Unique handle: letters, digits, dot, dash and underscore. pattern `^[a-zA-Z0-9][a-zA-Z0-9._-]*$` |
| `full_name` | string \| null | no | Display name from registration. |
| `first_name` | string \| null | no | Given name. |
| `last_name` | string \| null | no | Family name. |
| `display_name` | string | yes | Best available human-readable name. |
| `bio` | string \| null | no | Short self-description. |
| `profile_picture_url` | string \| null | no | Public URL of the profile picture. |
| `country` | string \| null | no | ISO 3166-1 alpha-2 country code. |
| `city` | string \| null | no | City of residence. |
| `timezone` | string | no | IANA timezone name. default `UTC` |
| `language` | string | no | Preferred language tag. default `en` |
| `theme` | `light` \| `dark` \| `system` | no | Selected colour scheme. default `system` |
| `accent_color` | string | no | Selected interface accent colour. default `indigo` |
| `is_active` | boolean | yes | Whether the account may be used. |
| `is_verified` | boolean | yes | Whether the email address has been confirmed. |
| `role` | `user` \| `support_agent` \| `admin` | no | Authorisation role of the account. default `user` |
| `is_superuser` | boolean | yes | Whether the account holds platform-wide privileges. Derived from `role`. |
| `onboarding_completed` | boolean | no | Whether the first-run onboarding flow has been finished. default `False` |
| `last_login` | string (date-time) \| null | no | Most recent successful sign-in, in UTC. |
| `deleted_at` | string (date-time) \| null | no | Soft-deletion time in UTC, when the account is closed. |

### Schema: UserRole

Authorisation role held by an account.

One of:

- `user`
- `support_agent`
- `admin`

### Schema: UserStatistics

How many accounts exist, by status.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `total` | integer | yes | Accounts in total, including closed ones. min `0.0` |
| `active` | integer | yes | Accounts that may be used. min `0.0` |
| `inactive` | integer | yes | Accounts suspended or closed. min `0.0` |
| `verified` | integer | yes | Accounts with a confirmed address. min `0.0` |
| `deleted` | integer | yes | Accounts that have been closed. min `0.0` |
| `superusers` | integer | yes | Live administrator accounts. min `0.0` |

### Schema: ValidationError


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `loc` | array of string \| integer | yes | — |
| `msg` | string | yes | — |
| `type` | string | yes | — |
| `input` | any | no | — |
| `ctx` | object | no | — |

### Schema: VersionInfo

Build and runtime version metadata.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `app_name` | string | yes | Application name. |
| `version` | string | yes | Application version. |
| `api_version` | string | yes | Currently served API version. |
| `environment` | string | yes | Deployment environment. |
| `python_version` | string | yes | Interpreter version running the service. |

### Schema: VisitCancel

Payload accepted when cancelling a viewing.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `reason` | string \| null | no | Why it is cancelled. |

### Schema: VisitCreate

Payload accepted when booking a viewing.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `property_id` | string (uuid) | yes | Property to view. |
| `visit_date` | string (date) | yes | Local date of the viewing. |
| `visit_time` | string (time) | yes | Local start time, e.g. `15:30`. |
| `notes` | string \| null | no | Anything to pass on. |

### Schema: VisitResponse

A booked viewing.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `id` | string (uuid) | yes | Primary identifier of the resource. |
| `created_at` | string (date-time) | yes | Creation time in UTC. |
| `updated_at` | string (date-time) | yes | Last modification time in UTC. |
| `property_id` | string (uuid) | yes | Property being viewed. |
| `property` | [`PropertySummary`](#schema-propertysummary) \| null | no | The listing, when it was loaded alongside. |
| `visit_date` | string (date) | yes | Local date of the viewing. |
| `visit_time` | string (time) | yes | Local start time. |
| `status` | `scheduled` \| `confirmed` \| `rescheduled` \| `completed` \| `cancelled` \| `no_show` | yes | Where the viewing is in its lifecycle. |
| `notes` | string \| null | no | Anything passed on to the agent. |
| `cancellation_reason` | string \| null | no | Why it was cancelled. |
| `cancelled_at` | string (date-time) \| null | no | When it was cancelled, UTC. |

### Schema: VisitStatus

Lifecycle of a scheduled property viewing.

One of:

- `scheduled`
- `confirmed`
- `rescheduled`
- `completed`
- `cancelled`
- `no_show`

### Schema: VisitUpdate

Payload accepted when moving a viewing.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `visit_date` | string (date) | yes | New local date. |
| `visit_time` | string (time) | yes | New local start time. |
| `notes` | string \| null | no | Replacement notes. |

### Schema: WorkingHoursResponse

Opening hours for one span of days.


| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `days` | string | yes | Span of days, e.g. `Monday - Friday`. |
| `opens` | string \| null | no | Opening time, or `null` when closed. |
| `closes` | string \| null | no | Closing time, or `null` when closed. |
| `is_closed` | boolean | yes | Whether the office is shut across this span. |
## Environment variables

All **137 settings** the application reads, generated from `app.core.config.Settings` so the list cannot drift from what the code actually loads. Values come from the environment, or from `.env` locally. Anything marked **required** has no default and the service will not start without it.

### Application

| Variable | Type | Default | Notes |
| --- | --- | --- | --- |
| `APP_NAME` | string | `Queryly` | — |
| `APP_ENV` | `development` \| `staging` \| `testing` \| `production` | `development` | — |
| `APP_VERSION` | string | `1.0.0` | — |
| `DEBUG` | boolean | `false` | — |
| `API_V1_PREFIX` | string | `/api/v1` | — |
| `HOST` | string | `0.0.0.0` | — |
| `PORT` | integer | `8000` | — |

### Security: signing keys, token lifetimes and origin policy

| Variable | Type | Default | Notes |
| --- | --- | --- | --- |
| `SECRET_KEY` | string | **required** | Secret — never commit a real value. |
| `JWT_SECRET` | string | — | Secret — never commit a real value. |
| `JWT_ALGORITHM` | string | `HS256` | — |
| `JWT_ISSUER` | string | `queryly` | — |
| `JWT_AUDIENCE` | string | `queryly-api` | — |
| `ACCESS_TOKEN_EXPIRE_MINUTES` | integer | `30` | — |
| `REFRESH_TOKEN_EXPIRE_DAYS` | integer | `30` | — |
| `RESET_TOKEN_EXPIRE_MINUTES` | integer | `30` | — |
| `JWT_LEEWAY_SECONDS` | integer | `10` | Leeway, in seconds, tolerated when validating ``exp``/``nbf``. |
| `CORS_ORIGINS` | string | `PydanticUndefined` | — |
| `CORS_ALLOW_CREDENTIALS` | boolean | `true` | — |
| `ALLOWED_HOSTS` | string | `PydanticUndefined` | — |

### Database

| Variable | Type | Default | Notes |
| --- | --- | --- | --- |
| `DATABASE_URL` | string | **required** | Secret — never commit a real value. |
| `DB_ECHO` | boolean | `false` | — |
| `DB_POOL_SIZE` | integer | `10` | — |
| `DB_MAX_OVERFLOW` | integer | `20` | — |
| `DB_POOL_TIMEOUT` | integer | `30` | — |
| `DB_POOL_RECYCLE` | integer | `1800` | — |
| `DB_CONNECT_TIMEOUT` | integer | `10` | — |
| `DB_COMMAND_TIMEOUT` | integer | `30` | — |

### Redis

| Variable | Type | Default | Notes |
| --- | --- | --- | --- |
| `REDIS_URL` | string | **required** | Secret — never commit a real value. |
| `REDIS_MAX_CONNECTIONS` | integer | `20` | — |
| `REDIS_SOCKET_TIMEOUT` | integer | `5` | — |
| `REDIS_SOCKET_CONNECT_TIMEOUT` | integer | `5` | — |
| `REDIS_KEY_PREFIX` | string | `queryly` | — |

### Logging

| Variable | Type | Default | Notes |
| --- | --- | --- | --- |
| `LOG_LEVEL` | string | `INFO` | — |
| `LOG_DIR` | path | `/Users/prom1/Desktop/Queryly/queryly_backen…` | — |
| `LOG_ROTATION` | string | `00:00` | — |
| `LOG_RETENTION` | string | `30 days` | — |
| `LOG_COMPRESSION` | string | `zip` | — |
| `LOG_SERIALIZE` | boolean | `false` | — |
| `LOG_TO_FILE` | boolean | `true` | — |

### External provider credentials and endpoints

| Variable | Type | Default | Notes |
| --- | --- | --- | --- |
| `GROQ_API_KEY` | string | — | — |
| `SEARCH_API_KEY` | string | — | Tavily credential. ``TAVILY_API_KEY`` is the name the provider itself uses and the one a deployment is most likely to set; the neutral spelling is kept so the search module never has to name its vendor. |
| `MAP_PROVIDER` | string | `openstreetmap` | — |
| `GEOCODING_PROVIDER` | string | `nominatim` | — |
| `BUSINESS_SEARCH_PROVIDER` | string | `overpass` | — |
| `NOMINATIM_BASE_URL` | string | `https://nominatim.openstreetmap.org` | — |
| `OVERPASS_API_URL` | string | `https://overpass-api.de/api/interpreter` | — |
| `USER_AGENT` | string | `Queryly/1.0` | — |

### AI chat (Groq)

| Variable | Type | Default | Notes |
| --- | --- | --- | --- |
| `GROQ_BASE_URL` | string | — | — |
| `GROQ_MODEL` | string | `llama-3.3-70b-versatile` | — |
| `GROQ_TEMPERATURE` | number | `0.7` | — |
| `GROQ_MAX_TOKENS` | integer | `1024` | — |
| `GROQ_TOP_P` | number | `1.0` | — |
| `GROQ_TIMEOUT_SECONDS` | number | `60.0` | — |
| `GROQ_MAX_RETRIES` | integer | `2` | — |
| `GROQ_STREAMING_ENABLED` | boolean | `true` | — |
| `CHAT_CONTEXT_MESSAGE_LIMIT` | integer | `20` | Number of past messages replayed as context on each turn. |
| `CHAT_MAX_MESSAGE_LENGTH` | integer | `8000` | Longest single message a user may send. |
| `CHAT_TITLE_LENGTH` | integer | `60` | Characters of the first user message used to title a new conversation. |

### Web search (Tavily)

| Variable | Type | Default | Notes |
| --- | --- | --- | --- |
| `TAVILY_BASE_URL` | string | `https://api.tavily.com` | — |
| `SEARCH_MAX_RESULTS` | integer | `6` | — |
| `SEARCH_TIMEOUT_SECONDS` | number | `20.0` | — |
| `SEARCH_MAX_RETRIES` | integer | `1` | — |
| `SEARCH_CACHE_TTL_SECONDS` | integer | `900` | — |
| `SEARCH_NEWS_CACHE_TTL_SECONDS` | integer | `300` | — |
| `SEARCH_STREAMING_ENABLED` | boolean | `true` | — |
| `SEARCH_DECISION_MODEL` | string | `llama-3.1-8b-instant` | Small, fast model used only to classify intent. |
| `SEARCH_ANSWER_MODEL` | string | — | Model that writes the grounded answer; falls back to the chat model. |
| `SEARCH_MIN_SCORE` | number | `0.3` | Results scoring below this are dropped before ranking. |
| `SEARCH_SNIPPET_MAX_CHARS` | integer | `600` | Characters of each result's snippet kept in the prompt. |
| `SEARCH_NEWS_WINDOW_DAYS` | integer | `7` | How recent a news result must be, in days, to count as fresh. |

### Maps, geocoding and nearby places (OpenStreetMap)

| Variable | Type | Default | Notes |
| --- | --- | --- | --- |
| `NOMINATIM_TIMEOUT_SECONDS` | number | `15.0` | — |
| `OVERPASS_TIMEOUT_SECONDS` | number | `45.0` | — |
| `NOMINATIM_MIN_INTERVAL_SECONDS` | number | `1.0` | Nominatim's usage policy allows at most one request per second from an application; this is the minimum gap the client enforces. |
| `OVERPASS_QUERY_TIMEOUT_SECONDS` | integer | `25` | Server-side budget handed to Overpass in the query header. |
| `GEOCODE_CACHE_TTL_SECONDS` | integer | `2592000` | — |
| `REVERSE_GEOCODE_CACHE_TTL_SECONDS` | integer | `604800` | — |
| `NEARBY_CACHE_TTL_SECONDS` | integer | `3600` | — |
| `NEARBY_DEFAULT_RADIUS_METERS` | integer | `3000` | — |
| `NEARBY_MAX_RADIUS_METERS` | integer | `25000` | — |
| `NEARBY_MAX_RESULTS` | integer | `20` | — |
| `NEARBY_PROMPT_RESULTS` | integer | `6` | Places returned to the model; the client may receive more. |

### Media uploads

| Variable | Type | Default | Notes |
| --- | --- | --- | --- |
| `MEDIA_ROOT` | path | `/Users/prom1/Desktop/Queryly/queryly_backen…` | Root of the local file store. ``UPLOAD_DIR`` is accepted as an alias so a deployment can use either spelling. |
| `MEDIA_URL_PREFIX` | string | `/media` | — |
| `MAX_UPLOAD_SIZE_BYTES` | integer | `5242880` | Largest upload accepted, in bytes. ``MAX_UPLOAD_SIZE_MB`` is the more natural thing to write in an environment file, so it is accepted too and converted below — one setting, two ways to express it, no chance of the two disagreeing. |
| `MAX_UPLOAD_SIZE_MB` | integer | — | Convenience spelling; overrides MAX_UPLOAD_SIZE_BYTES when set. |

### Email delivery

Two transports are supported and the choice is made by what is configured
rather than by a mode switch: Mailjet when it has a key pair, Resend otherwise.
One provider per deployment — there is no fallback chain.

| Variable | Type | Default | Notes |
| --- | --- | --- | --- |
| `MAILJET_API_KEY` | string | — | Secret — never commit a real value. Both halves are required: the API opens with basic auth over the pair, so one without the other is the same as neither. |
| `MAILJET_SECRET_KEY` | string | — | Secret — never commit a real value. |
| `MAILJET_FROM_EMAIL` | string | `no-reply@queryly.pk` | Address every message is sent from. Mailjet refuses to send from an address that has not been validated in the account, so this cannot be pointed anywhere convenient. |
| `MAILJET_FROM_NAME` | string | `Queryly` | — |
| `MAILJET_API_VERSION` | string | `v3.1` | Send API version. ``v3.1`` is the current one and the only one whose payload shape this client builds. |
| `MAILJET_TIMEOUT_SECONDS` | number | `15.0` | — |
| `RESEND_API_KEY` | string | — | Secret — never commit a real value. Used only when no Mailjet credential is configured. |
| `RESEND_BASE_URL` | string | `https://api.resend.com` | — |
| `RESEND_FROM_EMAIL` | string | `onboarding@resend.dev` | Address every message is sent from. Resend's shared sandbox sender (``onboarding@resend.dev``) only delivers to the account owner's own address — verify a domain and change this before real users exist. |
| `RESEND_FROM_NAME` | string | `Queryly` | — |
| `RESEND_REPLY_TO` | string | — | — |
| `RESEND_TIMEOUT_SECONDS` | number | `15.0` | — |
| `EMAIL_MAX_ATTEMPTS` | integer | `3` | Attempts made for a send that fails for a retryable reason. A 4xx is never retried — a rejected address stays rejected however often it is presented. |
| `EMAIL_RETRY_BACKOFF_SECONDS` | number | `2.0` | — |
| `EMAIL_ENABLED` | boolean | `true` | Master switch. With it off, messages are rendered and logged but never handed to a provider — what a test suite and a local environment want. |
| `SUPPORT_EMAIL` | string | `support@queryly.pk` | Support address. Printed in every email footer **and** the inbox every new support ticket is announced to, so changing it re-points the admin notification with it. |

### Re-engagement

| Variable | Type | Default | Notes |
| --- | --- | --- | --- |
| `COME_BACK_AFTER_HOURS` | integer | `18` | Idle hours before a "come back" message is considered. |
| `MISS_YOU_AFTER_DAYS` | integer | `7` | Idle days before a "we miss you" message is considered. |
| `REENGAGEMENT_COOLDOWN_DAYS` | integer | `14` | Days that must pass before the same re-engagement message is sent to the same person again. This is the anti-spam guarantee. |
| `REENGAGEMENT_BATCH_LIMIT` | integer | `200` | Largest number of recipients one re-engagement run will contact, so a misconfigured cron cannot mail the entire user base repeatedly. |

### Frontend

| Variable | Type | Default | Notes |
| --- | --- | --- | --- |
| `FRONTEND_URL` | string | `http://localhost:3000` | Base URL of the web client. Used to build the links mailed for a password reset and an email confirmation, so it must be the address a user's browser can actually reach — not the API's own origin. |
| `PUBLIC_BASE_URL` | string | `http://localhost:8000` | Public origin of this API. A stored file's URL is relative, which is what a browser on the same origin wants; a mail client cannot resolve one, so a media path embedded in an email is made absolute against this. |

### Outbound HTTP defaults

| Variable | Type | Default | Notes |
| --- | --- | --- | --- |
| `HTTP_TIMEOUT_SECONDS` | number | `15.0` | — |
| `HTTP_MAX_CONNECTIONS` | integer | `100` | — |
| `HTTP_MAX_KEEPALIVE_CONNECTIONS` | integer | `20` | Connections kept open between calls. Re-using a warm TLS connection is the single biggest win available on an outbound request. |
| `HTTP_KEEPALIVE_EXPIRY_SECONDS` | number | `30.0` | — |
| `HTTP_CONNECT_RETRIES` | integer | `2` | Transport-level retries for connection failures. Only idempotent connection errors are retried; a response that arrived is never replayed. |

### Caching

| Variable | Type | Default | Notes |
| --- | --- | --- | --- |
| `CACHE_ENABLED` | boolean | `true` | — |
| `CACHE_DEFAULT_TTL_SECONDS` | integer | `300` | — |
| `PROFILE_CACHE_TTL_SECONDS` | integer | `120` | — |
| `CONVERSATION_CACHE_TTL_SECONDS` | integer | `60` | — |
| `HISTORY_CACHE_TTL_SECONDS` | integer | `60` | — |
| `HEALTH_CACHE_TTL_SECONDS` | integer | `10` | — |
| `CONFIG_CACHE_TTL_SECONDS` | integer | `300` | — |
| `LOCATION_CACHE_TTL_SECONDS` | integer | `3600` | Default lifetime for location payloads that have no more specific TTL. |
| `CHAT_CACHE_ENABLED` | boolean | `false` | Caching a model's answer is off by default: two users asking the same question usually want two answers, and a conversation is stateful. |
| `CHAT_CACHE_TTL_SECONDS` | integer | `300` | — |

### Rate limiting

| Variable | Type | Default | Notes |
| --- | --- | --- | --- |
| `RATE_LIMIT_ENABLED` | boolean | `true` | — |
| `RATE_LIMIT_PER_MINUTE` | integer | `120` | — |
| `RATE_LIMIT_PER_HOUR` | integer | `3000` | — |
| `RATE_LIMIT_AI_PER_MINUTE` | integer | `20` | Tighter allowances for the endpoints that cost an upstream call. |
| `RATE_LIMIT_AI_PER_HOUR` | integer | `300` | — |
| `RATE_LIMIT_TRUST_PROXY_HEADERS` | boolean | `false` | Anonymous callers share an address far more often than signed-in ones, so an unauthenticated request costs less of the per-address budget. |
| `DUPLICATE_REQUEST_TTL_SECONDS` | integer | `30` | Seconds an identical in-flight request is rejected as a duplicate. |
| `REQUEST_DEDUPLICATION_ENABLED` | boolean | `true` | — |

### Monitoring

| Variable | Type | Default | Notes |
| --- | --- | --- | --- |
| `METRICS_ENABLED` | boolean | `true` | — |
| `SLOW_REQUEST_MS` | number | `1000.0` | Requests at or above this duration are counted, logged and sampled as slow. One threshold serves the access log and the metrics, so the two can never disagree about what "slow" means. |
| `SLOW_QUERY_MS` | number | `250.0` | Database statements at or above this duration are logged. |

### Background maintenance

| Variable | Type | Default | Notes |
| --- | --- | --- | --- |
| `EMPTY_CONVERSATION_RETENTION_HOURS` | integer | `24` | Empty conversations older than this are removed; a thread nobody wrote to is an abandoned draft, not history worth keeping. |
| `CONVERSATION_RETENTION_DAYS` | integer | `0` | Conversations untouched for this long are removed. ``0`` keeps them forever, which is the default: a user's transcript is their data. |
| `SEARCH_HISTORY_RETENTION_DAYS` | integer | `90` | — |
| `LOG_RETENTION_DAYS` | integer | `30` | — |
| `TEMP_FILE_RETENTION_HOURS` | integer | `24` | — |
