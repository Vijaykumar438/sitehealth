# SiteHealth - AI website health checker

Enter a URL, get a scored health report: technical SEO, on-page, content, performance, security and AI-search readiness. Every finding has Evidence / Impact / Fix / Confidence.

## Run

```powershell
cd SiteHealth
python -m venv .venv; .\.venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt   # requirements.txt is the runtime set used on Vercel
if (!(Test-Path .env)) { Copy-Item .env.example .env }
python app.py              # http://127.0.0.1:5100
python -m pytest tests
```

## Architecture

```
Browser (index / report pages, vanilla JS)
   |  POST /api/audits {url}      GET /api/audits/<id> (poll)
Flask app.py  -- rate limit, URL validation, security headers
   |
jobs.py (thread pool)
   |-- safe_http.py   SSRF-safe fetch (public IPs only, every redirect hop re-checked)
   |-- crawler.py     robots-aware same-site crawl + sitemap seeding -> per-page evidence
   |-- psi.py         Google PageSpeed / Core Web Vitals (parallel)
   |-- checks.py      ~40 checks -> findings (uses the parsers in vendor/)
   |-- scoring.py     category + overall score, priority, quick-win/strategic
   |-- ai.py          LLM summary (optional) with rule-based fallback
   |-- accounts.py    Firebase Authentication and private Firestore reports
   `-- store.py       SQLite, shareable guest /report/<id>
```

`sitehealth/vendor/` holds parsing scripts adapted from the [seo-agentic](https://github.com/buithang/seo-agentic) project. `parse_html.py` and `validate_schema.py` carry local patches (JSON-LD lists / `@graph`, fewer false positives). The originals also contain command-line and URL-fetching code that is not used here: only the pure parsing functions are called, and all network access goes through `safe_http.py`.

## Configuration (env or `.env`)

Copy `.env.example` to `.env` locally. On Vercel, add the same names under **Project → Settings → Environment Variables** (Production) and redeploy after any change. Blank values are ignored.

**Required for sign-in and private saved reports** (all of them; otherwise `/account` shows sign-in as unavailable):

| Variable | Purpose |
|---|---|
| `FIREBASE_PROJECT_ID` | Firebase project ID. Optional when `FIREBASE_SERVICE_ACCOUNT_JSON` is set (the JSON names its project); needed with local `gcloud` credentials or a key file path |
| `FIREBASE_WEB_API_KEY` | Firebase web API key (used server-side to exchange the Google ID token) |
| `FIREBASE_LOGIN_URI` | Sign-in callback URL, e.g. `https://<domain>/auth/login/callback`. Must be an authorised redirect URI on the OAuth client |
| `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` | Web OAuth client from the same Google Cloud project |
| `SECRET_KEY` | Long random string; signs session cookies and encrypts stored Google refresh tokens. Changing it signs everyone out and requires reconnecting Google |
| `FIREBASE_SERVICE_ACCOUNT_JSON` **or** `GOOGLE_APPLICATION_CREDENTIALS` | Server access to Firestore. Use the JSON variable on Vercel. Locally use a key file path outside the repo, or `gcloud auth application-default login` |

**Optional features:**

| Variable | Purpose | If unset |
|---|---|---|
| `GOOGLE_REDIRECT_URI` | Callback for the Analytics / Search Console connection, e.g. `https://<domain>/auth/google/callback` (also needs the client ID and secret above) | Analytics connection off |
| `LLM_API_KEY`, `LLM_BASE_URL`, `LLM_MODEL` | OpenAI-compatible API for the AI summary and E-E-A-T review. All three are required together | Rule-based summary |
| `PSI_API_KEY` | PageSpeed Insights key | PSI is heavily rate-limited |

**Tuning (defaults are fine; leave out unless you need to change them):** `MAX_PAGES` (25), `AUDITS_PER_HOUR` per IP (10), `MAX_CONCURRENT_AUDITS` (2), `HOST` (127.0.0.1), `PORT` (5100), `COOKIE_SECURE` (set to `1` on HTTPS hosts other than Vercel), `SITEHEALTH_DB` (guest SQLite path, local use).

**Set automatically by the platform (do not add):** `VERCEL`, `VERCEL_PROJECT_ID`, `K_SERVICE`.

## Firebase accounts and private reports

1. In the [Firebase console](https://console.firebase.google.com/), create a dedicated project. Enable **Authentication → Sign-in method → Google** and set a support email. Add `127.0.0.1` and your deployment hostname to **Authentication → Settings → Authorized domains**. Use the same hostname throughout a login.
2. Create the default **Cloud Firestore** database in production mode. Publish `firestore.rules` from this folder for this dedicated database. The browser has no direct database access. Do not overwrite unrelated rules on a shared project. The Admin SDK uses IAM, not client rules.
3. Under Project settings, register a web app and copy its project ID and web API key into `FIREBASE_PROJECT_ID` and `FIREBASE_WEB_API_KEY`. Enable the Identity Toolkit API. The key is used by the server, not by a browser SDK.
4. Use the Google web OAuth client configured for Firebase's Google provider in the same project. Set `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET`. Add **both** exact authorized redirect URIs to that client, keeping Firebase's own redirect intact:
   - `FIREBASE_LOGIN_URI=http://127.0.0.1:5100/auth/login/callback` for identity only.
   - `GOOGLE_REDIRECT_URI=http://127.0.0.1:5100/auth/google/callback` for optional read-only Analytics and Search Console consent.
5. Provide server-side Application Default Credentials with Firestore read/write and Firebase Authentication user read/session-cookie creation permissions. Prefer a managed service identity. For local development, set `GOOGLE_APPLICATION_CREDENTIALS` to the absolute path to a service-account JSON file **outside the repository**. Never paste JSON into the web form or commit it.
6. In `.env` set a stable, random `SECRET_KEY` (at least 32 random bytes). Changing it invalidates sessions and requires reconnecting Google. Use HTTPS callback URLs and `COOKIE_SECURE=1` in production. Restart SiteHealth and visit `/account` → **Continue with Google**. The first login creates the user. Login sessions last up to five days; sign-out clears this browser's session, not the saved connection.

### Deploying on Vercel

Vercel detects the Flask `app` in `app.py`. Configure the app's required variables under **Project → Settings → Environment Variables** for the Production environment. In addition to the Firebase and OAuth values above, set `FIREBASE_SERVICE_ACCOUNT_JSON` to the complete service-account JSON value for the server, and `SECRET_KEY`. Grant that account Firestore access and Firebase Authentication Admin permissions. Keep the service-account JSON server-side only; never use a `NEXT_PUBLIC_`/browser variable. Redeploy after changing variables. Guest SQLite uses `/tmp` on Vercel to avoid a read-only filesystem crash, but `/tmp` is ephemeral and not shared across function instances. The in-process thread-pool audit worker is also not a durable serverless job queue. **This deployment therefore does not provide durable guest history or reliable Vercel audit execution.** For the complete crawler, use a persistent Python service such as Cloud Run, Render or Railway with Firestore, or add a durable queue and external guest-report store before serving production traffic on Vercel.

Signed-in audits are private. Firestore stores a profile under `users/{uid}`, a list of reports under `audits`, compressed result chunks under each audit's `report` collection, per-URL `sites/.../scores`, and one optional `connections/google` document with encrypted refresh token and default GA4 property. The account page lists the latest 50 reports; trends use the latest 12 scores. Records persist until removed by an administrator. Firestore reads/writes, including polling, count toward project quotas. Guest audits remain shareable in SQLite and are not imported on sign-in. Guest connections do not transfer to a signed-in account.

## Connect Google (Search Console + Analytics 4)

1. In the same Google Cloud project, enable **Google Search Console API**, **Google Analytics Data API** and **Google Analytics Admin API**.
2. Configure the OAuth consent screen (add yourself as a test user while in Testing).
3. Use the client and redirect URIs above. For guest-only use the Analytics callback and Google client settings suffice. Set a persistent `SECRET_KEY`.
4. From `/account`, choose **Connect Google Analytics**, select the Google account and grant access. Choose a default GA4 property, then open **Search & traffic** on a report. Override the property per report if needed. Disconnect to switch accounts.

Scopes are read-only (`webmasters.readonly`, `analytics.readonly`). Traffic data is fetched on demand, cached in memory for five minutes per connection, and never saved in reports. Testing-mode refresh tokens can expire after seven days.

## Production notes

- Behind a proxy (including Vercel) `request.remote_addr` is the proxy: add `ProxyFix` before relying on the per-IP limit.
- `safe_http` checks DNS before each request; a DNS-rebinding race is still theoretically possible. For hostile multi-tenant use, run the crawler in a network-isolated environment.
- Not built yet: scheduled re-audits, competitor and keyword analysis, content briefs, JS-rendered crawling, PDF export.
