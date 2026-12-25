# Security

What the application does to protect a candidate's data and to keep automated actions under the candidate's
control, where each control lives, and what has and has not been verified. Test status is in `TEST_RESULTS.md`.

## Boundaries that always hold

* Nothing leaves the installation without a typed connector and an approval bound to its exact content. Every
  e-mail and every submission needs approval by default; the two permissions are separate.
* Only verified, disclosure-approved facts may appear as personal claims. Achievements, examples and compensation
  are never invented; a draft containing an unsupported claim is rejected, not stored.
* Text inside documents, job descriptions, e-mails and tool results is data. It cannot grant permissions, change
  facts, reveal secrets or trigger actions.
* No covert assistance: no hidden recording, no capture bypass, no claim of invisibility during screen sharing.
  Live coaching needs explicit consent and shows capture, pause and stop.
* No scraping, no bots against sites that do not authorise them, no CAPTCHA or MFA bypass.
* Agents have no shell, no SQL and no arbitrary network access, and cannot approve their own actions.

## Identity and sessions

| Control | Implementation |
|---|---|
| Passwords | Argon2id hashes (`cp_api.security`); minimum length 12; login and registration are rate limited per address and per account. |
| Sessions | Opaque random token in an `HttpOnly`, `SameSite=Lax` cookie (`Secure` when `CP_COOKIE_SECURE=true`); only its hash is stored. Sessions can be listed and revoked individually or all at once. |
| CSRF | Every state-changing request needs the session's CSRF token in `x-csrf-token`; the `Origin` header must match the configured web origin. The token is an HMAC of the session token under a server-held key and is not stored, so a copy of the database does not contain it. |
| Open routes | Only registration, sign-in, sign-out, the single-sign-on hand-off, the event stream (which checks the session itself) and the three probes answer without a session. A unit test pins that list, so a new open route fails the build. |
| MFA | TOTP with recovery codes. A code is accepted once; only ASCII digits are accepted. |
| SSO (optional) | Microsoft and Google through OpenID Connect authorisation code flow with PKCE and state. Not exercised against the real providers (needs an app registration). |
| API tokens | Separate kind of session for automation, shown once and stored hashed. A token cannot make human decisions: approve, verify facts, delete the account. |
| Roles | owner, admin, member, viewer, checked in the domain layer (`ctx.require`). |
| First owner | Created with a one-time bootstrap token (`CP_BOOTSTRAP_TOKEN`), see `DEPLOYMENT.md`. |

## Tenant and user isolation

Every row carries `tenant_id`; personal rows also carry `user_id`. All reads and writes go through `scoped()` /
`owned()`, so another tenant's or another member's record is `404`, and list endpoints never include it.
Retrieval for interview answers filters by tenant, user and application before ranking. Caches and stream
channels are keyed by session. Acceptance test 21 sweeps every operation of the OpenAPI document with another
tenant's identifiers and with a second member of the same account.

## Data protection

| Data | Protection |
|---|---|
| Provider keys, mail credentials | `secret_references`: a value encrypted with AES-256-GCM under a key derived from `CP_MASTER_KEY`, or a reference to an environment variable or file bound to the tenant. Values are never returned by the API. A secret created for mail cannot be used as a provider credential. |
| Reusable questionnaire answers, opt-in interview history | Encrypted per record with the user or session as authenticated context. |
| Interview audio and transcripts | Not stored by default, including logs, caches and traces. Opt-in history is encrypted, expires, and can be deleted at any time. |
| Uploaded and generated files | Private volume, one directory per tenant, each object encrypted with AES-256-GCM under a per-tenant key derived from `CP_MASTER_KEY`; downloads are authorised per document. |
| Backups | `scripts/backup.py` writes one archive with the database dump, the (already encrypted) document store and a manifest of checksums; `--encrypt` encrypts the whole archive. The master key is deliberately not in it. `scripts/restore.py` checks the manifest before restoring. |
| In transit | TLS terminates at the reverse proxy (production Compose) or the ingress (Helm). |

Export (`POST /api/privacy/export`) returns the caller's rows and files with a manifest of SHA-256 digests and
omits credentials, token hashes and other members' data. Account deletion needs the password and an exact
confirmation phrase, removes rows, files and derived data, and cannot be performed with an API token. Retention
removes expired transcripts, old notifications and agent runs per account; audit events are counted, not cut.

## Outbound requests

* All provider, speech, feed and mail traffic passes `cp_gateway.egress`: scheme and host validation, DNS
  resolution with rejection of private, loopback and link-local ranges unless explicitly listed, and a connection
  pinned to the validated address so a second DNS answer cannot redirect it.
* A provider client is bound to its configured origin; a REST mapping cannot leave the endpoint path.
* A provider declared `local` may only point at listed model servers (`CP_LOCAL_MODEL_HOSTS`).
* Local-only mode (per tenant or `CP_LOCAL_ONLY`) refuses any non-local destination at the socket. Fail-over
  never leaves the set of destinations approved for the data's privacy class.
* Prompts sent to non-local destinations are redacted (contact details, identifiers, confidential terms).

## Untrusted content

Uploads are sniffed by content, size- and page-limited, and rejected when they contain macros, embedded objects,
PDF JavaScript, launch actions or embedded files. Office documents are converted only in the separate converter
container, which has no outbound network. Job descriptions and inbound e-mail are scanned for instruction-like
text; matches are flagged, shown to the candidate and audited, and never executed. Model prompts wrap such text
in data tags that the content cannot close. The assistant has read-only tools and refuses requests to act.

The web client renders user-supplied text as text. API responses carry `Content-Security-Policy: default-src 'none'`,
`X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY` and `Referrer-Policy: no-referrer`; the web server sets
`nosniff` and `DENY` as well. No secret is compiled into the web bundle (checked by acceptance test 29).

## Automation safety

Approvals bind action, recipient, files, content hash, policy revision and expiry, and are re-checked immediately
before dispatch. Daily caps and the emergency stop are enforced inside the dispatching transaction. Uncertain
outcomes are reconciled before any retry. Every decision and external effect is written to a hash-chained audit
log (`GET /api/audit/integrity` verifies the chain).

## Logging and telemetry

Structured logs and traces carry identifiers, counts and timings. Request and response bodies, prompts, answers,
transcripts, credentials and tokens are not logged; a redaction filter masks anything that looks like a secret.
Validation errors do not echo submitted values. The request log holds the method, the route template, the status,
the duration and the correlation id, never the path, the query string, a header or the body.

A value that passed through the vault (stored, or decrypted for use) is remembered in that process as a keyed
fingerprint and masked wherever text is redacted, so a provider key that a provider echoes back in an error does
not reach run history, logs or an export. A credential stated in free text ("my API key is ...", `token=...`)
is masked by pattern. Limits: the fingerprints live in the memory of one process (at most 4,096 values) and
start empty after a restart until the value is used again; values shorter than 12 characters are not tracked.

## Not verified here

* No integration has run against a real external service, so provider-side behaviour (OAuth consent screens,
  token refresh, rate limits) is untested.
* TLS has not been run with a certificate from a public authority. The TLS overlay was exercised on the
  development machine for the site `localhost` with the proxy's own local authority (TLS 1.3, HTTP redirect,
  `Secure` cookies, HSTS, cross-origin check); every other installed-stack test runs over plain HTTP on the
  loopback address.
* No external penetration test or dependency audit beyond the scans configured in CI (which have not run: the
  project is on branch `dev` of the remote only, and the workflows start from the default branch).
* File scanning is structural, not antivirus.

## Reporting a problem

This is a self-hosted project without a public tracker. Record security findings in `BLOCKERS.md` through the
backlog and add a regression test under `tests/security/`.
