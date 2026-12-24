# SiteHealth — how the product works

*A diagram-first overview for product owners, users and stakeholders. This describes the current implementation, not a future roadmap.*

## 1. The product at a glance

A person submits a website they are allowed to audit. SiteHealth reads a limited sample of its public pages, checks them, and returns a report with a score, evidence, and suggested fixes. Signing in saves the report to that person's account. Connecting Analytics is a separate, optional permission.

```mermaid
flowchart LR
    PERSON[Website owner] -->|Signs in and enters a site| APP[SiteHealth on Vercel]
    APP -->|Safely reads public pages| SITE[Website being audited]
    APP -->|Optional speed and Core Web Vitals check| PSI[Google PageSpeed Insights]
    APP -->|Optional wording assistance| AI[Configured AI provider]
    APP -->|Saves account, audits and scores| DB[(Firebase Firestore)]
    PERSON -->|Optional, separate read-only approval| GOOGLE[Google Analytics and Search Console]
    APP -->|Reads approved traffic data| GOOGLE
    APP -->|Shows progress, scores and findings| PERSON
```

## 2. What happens during an audit

The progress display reflects the work SiteHealth reports while the audit runs. On Vercel the request stays open while the audit runs; progress events are sent back to the browser. The finished report is saved before the audit request completes.

```mermaid
sequenceDiagram
    actor Owner as Website owner
    participant Browser as SiteHealth page
    participant App as SiteHealth on Vercel
    participant Pages as Public website pages
    participant PSI as PageSpeed Insights
    participant AI as AI provider (optional)
    participant Firestore as Firebase Firestore

    Owner->>Browser: Sign in and submit website address
    Browser->>App: Start audit
    App->>Firestore: Create private audit record
    App-->>Browser: Audit started
    App->>Pages: Discover and read public pages (up to 25)
    loop While pages are checked
        App-->>Browser: Send progress and current stage
    end
    par Page-speed check
        App->>PSI: Request mobile speed and Web Vitals (if configured)
    and Site checks
        App->>Pages: Check technical SEO, content, links and security
    end
    App->>AI: Request optional summary and content review
    App->>Firestore: Save report, findings and score history
    App-->>Browser: Finish progress stream
    Browser->>App: Open saved report
    App->>Firestore: Load this owner's report
    App-->>Owner: Show score, trends, evidence and recommended fixes
```

**Important:** Vercel must keep the audit request running until the crawl completes. The function limit is configured to 300 seconds. A very slow or blocked website can still make an audit fail or time out.

## 3. Sign-in and optional Google Analytics access

There are two distinct Google approvals. The first proves who the person is so SiteHealth can create a private account. The second is optional and lets SiteHealth read that person's chosen Analytics and Search Console properties. Signing in does not automatically grant traffic-data access.

```mermaid
flowchart TB
    PERSON[Person] -->|Continue with Google| GOOGLE[Google sign-in]
    GOOGLE -->|Confirms identity| FIREAUTH[Firebase Authentication]
    FIREAUTH -->|Verified sign-in| APP[SiteHealth server]
    APP -->|Creates protected browser session| BROWSER[Signed-in browser]
    BROWSER -->|Runs audits as this account| APP
    APP -->|Reads or saves only this account's records| USERDATA[(Firestore account records)]

    PERSON -. Optional: Connect Google .-> CONSENT[Google read-only consent]
    CONSENT -->|Allows chosen scopes| APIS[Search Console and Analytics APIs]
    APIS -->|Traffic and search metrics on request| APP
    APP -->|Shows alongside audit findings| BROWSER
```

Google Analytics numbers are requested when needed, cached briefly in the running app, and **not written into the saved audit report**. SiteHealth does not make changes to a user's Google properties.

## 4. What information is stored, and where

```mermaid
flowchart LR
    APP[SiteHealth server] -->|Account profile| PROFILE[(Firebase: user profile)]
    APP -->|Audit status and address| AUDITS[(Firebase: private audit list)]
    APP -->|Report results| REPORT[(Firebase: saved report data)]
    APP -->|Health score and date| SCORES[(Firebase: site score history)]
    APP -->|Encrypted Google refresh token and selected property| CONNECTION[(Firebase: optional Google connection)]
    APP -->|Temporary five-minute cache| CACHE[Running app memory]

    BROWSER[User browser] -->|Requests own report through the server| APP
    BROWSER -. No direct database access .-> PROFILE
    BROWSER -. No direct database access .-> REPORT
    GOOGLE[Google APIs] -->|Traffic data returned for this request| CACHE
```

- **Firebase Authentication** identifies the signed-in person.
- **Firestore** holds private account reports and trends. The browser asks SiteHealth for its data; it does not connect directly to the database.
- The optional Google refresh token is encrypted by the server before it is saved.
- Google traffic results are not part of public or saved audit reports.
- There is no guest audit mode on Vercel: anonymous audit records would be temporary and could disappear between serverless requests. In local development, guest audits use a local SQLite database instead.

## 5. Where each responsibility lives

```mermaid
flowchart TB
    subgraph VERCEL[Website and audit service — Vercel]
        WEB[Landing page, account and report screens]
        GUARD[Checks sign-in, validates website address and protects routes]
        CRAWL[Reads public pages safely and respects crawl rules]
        CHECKS[Finds issues and assembles evidence]
        SCORE[Builds scores, trends and priority order]
        WEB --> GUARD --> CRAWL --> CHECKS --> SCORE
    end
    subgraph FIREBASE[Account data — Firebase]
        AUTH[Google sign-in through Firebase Authentication]
        STORE[(Private audit reports, account and score history)]
    end
    subgraph CONNECTED[Optional external services]
        PSI[Google PageSpeed Insights]
        GSC[Google Search Console]
        GA[Google Analytics]
        LLM[AI provider, if configured]
    end
    GUARD <--> AUTH
    SCORE --> STORE
    CRAWL --> PSI
    CRAWL --> GSC
    CRAWL --> GA
    CHECKS --> LLM
```

## 6. Current scope

- Audits up to **25 public pages** per site, subject to the site's availability and crawl rules.
- Checks technical SEO, on-page elements, content, internal links, security, structured data and social/AI-readiness signals.
- Adds PageSpeed Insights when configured and available.
- Uses an AI service only when its settings are configured; otherwise uses rule-based summaries.
- Offers account sign-in, private saved reports, historical health scores, and separately approved read-only Google traffic data.
- Scores are a directional product measurement, not a Google ranking or guarantee.

Subscriptions and billing, scheduled audits, competitor/keyword research, automatic fixes, browser-rendering JavaScript-only pages and a durable job queue are **not implemented**. Vercel audit requests are time-limited, so this design is for the current product stage—not yet a high-volume crawl platform.
