# Authorised access paths: job sources, mail, calendar, speech — checked 2026-12-24

Source: a read-only research pass over official documentation and terms pages. Nothing here was exercised
against a live service; every connector built from it carries `untested` / `mock` evidence until an
authorised run is recorded. **NOT VERIFIED** = the official page could not be opened or did not state it.

## Public posting feeds (discovery only; an employer publishes these for job sites)

### Greenhouse Job Board API — docs.greenhouse.io/job-board.html
- `GET https://boards-api.greenhouse.io/v1/boards/{board_token}/jobs?content=true` → `{"jobs":[…],"meta":{"total"}}`; no pagination.
- Item: `id`, `internal_job_id`, `title`, `updated_at`, `requisition_id`, `location{name}`, `absolute_url`, `metadata`; with `content=true`
  also `content` (HTML-escaped), `departments`, `offices`. Single job: `GET …/jobs/{id}?questions=true&pay_transparency=true`
  adds `first_published`, `application_deadline`, `questions`, `pay_input_ranges`.
- No auth for GET. "Requests may be rate limited" (no number).
- Apply (`POST …/boards/{token}/jobs/{id}`) needs the **employer's** Job Board API key (HTTP Basic) → not usable by a candidate tool.

### Lever Postings API — github.com/lever/postings-api
- `GET https://api.lever.co/v0/postings/{site}?mode=json&skip=&limit=` (EU: `api.eu.lever.co`). Filters `location`, `commitment`, `team`, `department`.
- Item: `id`, `text`, `categories{location,commitment,team,department,allLocations}`, `country`, `descriptionPlain`, `lists[{text,content}]`,
  `additionalPlain`, `hostedUrl`, `applyUrl`, `workplaceType` (`on-site|onsite|remote|hybrid|unspecified` — normalise), `salaryRange{currency,interval,min,max}`.
  `createdAt` (epoch ms) is returned but undocumented.
- No auth for GET; fetch server-side. Apply needs the employer's API key → use `applyUrl`.

### SmartRecruiters Posting API — developers.smartrecruiters.com/reference/v1listpostings
- `GET https://api.smartrecruiters.com/v1/companies/{companyIdentifier}/postings?limit=(≤100)&offset=` → `{totalFound,limit,offset,content[]}`.
- Item: `id`, `uuid`, `name`, `refNumber`, `company{identifier,name}`, `releasedDate`, `location{city,region,country,remote,hybrid}`, `industry`,
  `department`, `typeOfEmployment`, `experienceLevel`. Detail `GET …/postings/{id}` adds `jobAd.sections{companyDescription,jobDescription,qualifications,
  additionalInformation}` (each `{title,text}`), `applyUrl`, `postingUrl`, `active`.
- Listed under "Without Authentication" for public data. Unauthenticated rate limit NOT VERIFIED.
- Application API is "for customers and partners", OAuth-protected → use `applyUrl`.

## Enterprise ATS — no candidate-side API
- Workday: REST needs an API client registered in the employer's tenant + OAuth.
- SAP SuccessFactors: OData `JobRequisition`/`JobApplication` need an authenticated user of the customer instance with Recruiting permissions.
- Oracle Recruiting: candidate-experience endpoints are documented as "only for Oracle internal use".

## Job boards — no authorised discovery or apply API for an individual job seeker
| Site | Finding | Page |
|---|---|---|
| LinkedIn | Talent Solutions APIs are for ATS partners/customers. User Agreement §8.2 prohibits scraping and bots | linkedin.com/legal/user-agreement |
| Indeed | Partner docs are employer/ATS-side. ToS §21 bans automated systems incl. agentic AI; §A.3 bans automating Indeed Apply | indeed.com/legal |
| Naukri | Terms prohibit automated crawling/scraping | naukri.com/termsconditions |
| Foundit | Terms prohibit copying/crawling data | foundit.in/info/terms-of-use |
| Glassdoor | "no longer supports API partnerships"; terms ban automated agents | help.glassdoor.com (Glassdoor-API), glassdoor.com/about/terms |
| Cutshort | API/MCP access is discretionary, for customers' own hiring; §7 bans automated access | cutshort.io/terms |
| Hirist, iimjobs | Terms exclude robots; user must not circumvent | hirist.com/terms, iimjobs.com/terms |
| Instahyre | Must not scrape without written consent | instahyre.com/terms |
| Wellfound | Terms ban scraping and automated systems | wellfound.com/terms |
| Shine, TimesJobs | terms page NOT VERIFIED (could not be opened) — treated as no API, manual only | — |
| Google Cloud Talent Solution | Searches only jobs you upload to your own project — not a public index | docs.cloud.google.com/talent-solution |
| Google Search jobs | JobPosting structured data / Indexing API are for employers and job-site owners | developers.google.com/search |
| Microsoft / Amazon / Google careers | no public API documentation found — NOT VERIFIED; manual only | — |

Consequence for this product: for all of the above the supported paths are **job-alert e-mail parsing, manual URL/text
capture and CSV/XLSX import**; the candidate submits on the site and confirms it. No scraping, no browser automation.

## Microsoft Graph (v1.0, `https://graph.microsoft.com/v1.0`)
- Send: `POST /me/sendMail` body `{"message":{…},"saveToSentItems":true}`, delegated `Mail.Send`, returns `202`.
- Draft then send (gives ids for tracking): `POST /me/messages` (`Mail.ReadWrite`, `201` with `id`, `conversationId`, `internetMessageId`)
  → `POST /me/messages/{id}/send` (`Mail.Send`, `202`).
- Message JSON: `subject`, `body{contentType:"Text",content}`, `toRecipients[{emailAddress{address}}]`, `ccRecipients`,
  `attachments[{"@odata.type":"#microsoft.graph.fileAttachment","name","contentType","contentBytes"(base64)}]` (inline only < 3 MB;
  3–150 MB via `createUploadSession`). Custom headers only at creation and must start with `x-`.
- Incremental inbox: `GET /me/mailFolders/inbox/messages/delta` (least privilege `Mail.ReadBasic`; `Mail.Read` for bodies); follow
  `@odata.nextLink` until `@odata.deltaLink`; store the whole deltaLink. `Prefer: odata.maxpagesize=N`. Items may be `@removed`.
- Threading: `conversationId`, `internetMessageId`; `In-Reply-To` only via `$select=internetMessageHeaders`.
- Calendar: `POST /me/events` (`Calendars.ReadWrite`, `201`), `transactionId` for idempotency, `Prefer: outlook.timezone="…"`.
- OAuth 2.0 auth code + PKCE: authorize `https://login.microsoftonline.com/{tenant}/oauth2/v2.0/authorize`, token `…/oauth2/v2.0/token`,
  tenant `common|organizations|consumers|<id>`; params `client_id`, `response_type=code`, `redirect_uri`, `scope`, `state`, `code_challenge`,
  `code_challenge_method=S256`; token `grant_type=authorization_code`, `code`, `redirect_uri`, `code_verifier`, `client_id` (no secret for public
  clients); `offline_access` for a refresh token; replace the stored refresh token on every refresh.
- Docs: learn.microsoft.com/en-us/graph/api/user-sendmail , /message-send , /message-delta , /user-post-events ,
  learn.microsoft.com/en-us/entra/identity-platform/v2-oauth2-auth-code-flow

## Gmail API (`https://gmail.googleapis.com`)
- `POST /gmail/v1/users/me/messages/send` body `Message` (`raw` = base64url RFC 2822; `threadId` to stay in a thread — literal field usage
  NOT VERIFIED on the reference page; threading guide requires `threadId`, RFC 2822 `References`/`In-Reply-To`, matching `Subject`).
- `POST /gmail/v1/users/me/drafts`; `GET /gmail/v1/users/me/messages?q=&maxResults=(≤500)&pageToken=` → ids only;
  `GET /gmail/v1/users/me/history?startHistoryId=&historyTypes=messageAdded` (404 → full sync).
- Scopes: `gmail.send` **Sensitive**; `gmail.readonly`, `gmail.compose`, `gmail.modify`, `gmail.metadata`, `https://mail.google.com/` **Restricted**
  (restricted-scope verification, security assessment when data is stored on servers).
- OAuth (installed app): auth `https://accounts.google.com/o/oauth2/v2/auth`, token `https://oauth2.googleapis.com/token`, loopback redirect
  `http://127.0.0.1:port`, always PKCE S256. Apps in "Testing" get refresh tokens that expire in 7 days.
- Calendar: `POST https://www.googleapis.com/calendar/v3/calendars/{calendarId}/events` (`start`, `end` required), scope `calendar.events`.
- Docs: developers.google.com/workspace/gmail/api/reference/rest/v1/users.messages/send , /guides/threads , /auth/scopes ,
  developers.google.com/identity/protocols/oauth2/native-app

## IMAP / SMTP
- Gmail: `imap.gmail.com:993`, `smtp.gmail.com:465|587`. Legacy passwords are off; OAuth (SASL XOAUTH2, scope `https://mail.google.com/`)
  or a 16-character **app password** (needs 2-Step Verification; "not recommended").
- Microsoft 365: basic auth removed for IMAP/POP; SMTP AUTH basic is off by default from end of December 2026. Use OAuth: scopes
  `https://outlook.office.com/IMAP.AccessAsUser.All`, `https://outlook.office.com/SMTP.Send`, `offline_access`; XOAUTH2
  `base64("user=" + user + "\x01auth=Bearer " + token + "\x01\x01")`.
- Outlook.com: OAuth2 required since 16 Sep 2024; `outlook.office365.com:993`, `smtp-mail.outlook.com:587`.
- Generic SMTP/IMAP with a password therefore only fits providers that still allow it (self-hosted or app passwords).

## Speech-to-text
| Provider | Endpoint | Notes |
|---|---|---|
| Azure AI Speech | `POST https://{resource}.cognitiveservices.azure.com/speechtotext/transcriptions:transcribe?api-version=2025-10-15` multipart `audio`, `definition={"locales":[…]}`; header `Ocp-Apim-Subscription-Key` | short audio: `…/stt/speech/recognition/conversation/cognitiveservices/v1?language=` with `Content-Type: audio/wav; codecs=audio/pcm; samplerate=16000`; real-time WebSocket NOT VERIFIED |
| Google Speech-to-Text v2 | `POST https://speech.googleapis.com/v2/projects/*/locations/*/recognizers/_:recognize` body `config`, `content` (base64) | OAuth `cloud-platform` |
| AWS Transcribe streaming | HTTP/2 `POST /stream-transcription` on `transcribestreaming.{region}.amazonaws.com`, or presigned `wss://…:8443/stream-transcription-websocket` | SigV4 service `transcribe`, event-stream encoding |
| Deepgram | `POST https://api.deepgram.com/v1/listen?model=nova-3` · `wss://api.deepgram.com/v1/listen?encoding=&sample_rate=&interim_results=` | `Authorization: Token <key>`; server messages `Results`, `UtteranceEnd`, `SpeechStarted`; client `KeepAlive`, `Finalize`, `CloseStream` |
| OpenAI | `POST https://api.openai.com/v1/audio/transcriptions` multipart `file`, `model` (`gpt-transcribe`) | `response_format` `json|text|verbose_json|…`; `stream=true` → SSE |
| Local (faster-whisper / whisper.cpp server) | operator-configured OpenAI-compatible endpoint | wire format = OpenAI transcription API |
