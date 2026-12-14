# NEXUS AI project status

Updated: 2026-12-13

## Current assessment

The repository contains a FastAPI backend, a React/Vite dashboard, SQLite-backed
paper and customer storage, Solana discovery and safety agents, a paper-only
execution pipeline, and a polling Telegram bot. The code and automated tests
support a controlled local demonstration. Read-only connectivity to several
public providers was verified. The customer-selected paper-order backend path
was exercised end-to-end with explicitly mocked providers; no real customer
order was placed. Real-browser owner enrollment and the full live-provider to
customer-ledger workflow remain unverified. Do not treat automated or mocked
integration tests as proof of live-provider behavior.

## Architecture map

| Area | Implementation |
|---|---|
| Backend entry and lifecycle | `main.py`; constructs the central engine, paper portfolio, customer services, owner store, and Binance stream |
| Public/read-only routes | `api/read_only.py`; cached status, market, discovery, safety, and owner-protected portfolio/performance views |
| Owner authentication and administration | `api/owner_auth.py`, `api/owner.py`, `api/owner_device_cli.py`; one-time device enrollment, persistent session hashes, CSRF, cycle controls and reports |
| Customer authentication and accounts | `api/customer.py`, `api/customer_accounts.py`; Argon2 passwords, server-derived session identity, independent customer ledger files and per-ledger locking |
| Agent orchestration | `agents/central_engine.py`; discovery, analysis, strategy, token safety, risk, paper execution, portfolio and audit stages |
| Market and safety integrations | `agents/token_discovery.py`, `agents/token_safety_inspector.py`, `market_data/`; DexScreener, RugCheck, Solana RPC, pool and LP evidence, Binance stream, Jupiter quote-only API |
| Paper ledger | `agents/trade_executor.py`, `agents/portfolio_manager.py`; quotes and risk-gated simulated orders, persistence and cycle reports |
| Web dashboard | `frontend/src/App.jsx`; API clients under `frontend/src/api/`, data hooks under `frontend/src/hooks/`, account and owner panels under `frontend/src/components/` |
| Telegram | `telegram_bot.py`; public read-only commands; administrator commands require an already authenticated owner session |
| Legacy dashboard | `dashboard/app.py`; minimal Streamlit status page, separate from the React/Vite product dashboard |

## Data stores

- `data/customer_accounts/customers.sqlite3` is the active customer identity and session database. It was empty at the last read-only inspection.
- `data/nexus_customers.sqlite3` was empty and has no application references at the last code search. It has not been merged, migrated, or deleted.
- `data/customer_portfolios/` stores one SQLite ledger per customer identity.
- `data/nexus_owner_auth.sqlite3` stores owner enrollment and device hashes. No active owner device or valid enrollment code was present at the last inspection.
- `data/nexus_paper_trading.sqlite3` contains the personal paper account and cycle reports. The paper account had a 2,000 USD configured and persisted starting/cash balance, no positions, and no trades at the last inspection. Its file mode is now restricted to `0600`; initialization rejects symlink paths. No balances were reset.

Database creation uses `CREATE TABLE IF NOT EXISTS`; this is not a migration system. SQLite and local filesystem locks suit a single-host initial deployment. Multi-host deployment, network filesystems, backup/restore procedures, and schema migrations require further design and verification.

## Authentication and security

- Customer password hashes use Argon2. Customer IDs used for ledger selection come from the authenticated server-side session.
- Customer and owner sessions use separate cookies and stores. State-changing API routes enforce exact same-origin validation and CSRF checks.
- Owner enrollment is single-device and uses a short-lived one-time code. The code is issued manually from the backend terminal; this document does not issue or revoke credentials.
- In Codespaces, the Vite proxy may restore a narrowly derived public Origin only for same-origin POST requests under `/api/`. FastAPI still compares the Origin with the configured or environment-derived exact origin.
- Failed origin checks now emit structured diagnostics with the decision, safe Origin/referrer origins, `Sec-Fetch-Site`, Host, method/path, and exact-match booleans. Cookie values, CSRF values, authorization headers, query strings, and referrer paths are omitted. Successful checks are recorded at debug level.
- Outside Codespaces, development/test mode permits only exact `http://localhost:5173` and `http://127.0.0.1:5173` origins to account for Vite proxying. Production does not receive this allowance, and when Codespaces metadata exists the derived HTTPS origin is required.
- `TRADING_MODE` accepts only `paper`; configuration for another mode fails startup. The executor exposes no live-execution implementation, and the health endpoint reports live execution disabled.
- Token-safety evidence that is missing, stale, contradictory, or unknown must not authorize a paper order; RiskCommand is a separate approval gate.
- Do not place credentials in frontend code or documentation. Keep `.env` private and out of Git.

## Owner enrollment 403 investigation

The frontend sends `POST /api/auth/enroll` through the Vite `/api` proxy. The
proxy restoration requires all of the following: `Origin` equals
`http://localhost:5173`, `Sec-Fetch-Site` equals `same-origin`, `Referer` parses
to the exact environment-derived Codespaces frontend origin, and Codespaces
name/domain metadata passes strict validation. If those conditions do not
match, Vite leaves Origin unchanged. FastAPI then accepts only an exact
configured or environment-derived origin and returns `403 Same-origin request
required.` otherwise. Session cookies are host-only, `HttpOnly` for the owner
credential, `Secure` on Codespaces, `SameSite=Lax`, and scoped to `/`; enrollment
also returns the CSRF token required by later owner writes.

Automated tests cover the proxy predicate, strict backend rejection, enrollment,
cookie attributes, CSRF, protected reads, revocation, and expired codes. A
temporary FastAPI app and Vite server using a disposable database were also
exercised over localhost with synthetic browser headers. Enrollment, secure
cookie attributes, session retrieval, a protected owner read, cross-origin
rejection, CSRF rejection, logout, and revocation all passed through the real
Vite proxy. This confirms the end-to-end path for the expected headers; it does
not reveal which headers the failing real browser sent. No browser or browser
automation tool was available. Therefore the reported live 403 remains
**IMPLEMENTED BUT NOT LIVE-VERIFIED**; its exact runtime cause is unresolved.
Do not issue/revoke a persistent pairing code to investigate.

At the latest environment check, Codespaces metadata was available and the
project's configured frontend origin matched the environment-derived origin.
For a human browser check, collect the failed request's method/path and status,
plus only these DevTools Request Headers: `Origin`, `Sec-Fetch-Site`,
`Referer` (origin only), and `Host`. Report whether `X-CSRF-Token` is present,
without its value. Do not share Cookies, `Set-Cookie`, authorization headers,
the CSRF value, or request bodies. For a same-origin request, the browser's
`Origin` and Referer origin should equal the exact page origin
`https://<CODESPACE_NAME>-5173.<GITHUB_CODESPACES_PORT_FORWARDING_DOMAIN>` and
`Sec-Fetch-Site` should be `same-origin`. The Vite restoration rule additionally
requires its inbound request headers to have `Origin: http://localhost:5173`,
that same `Sec-Fetch-Site`, and a Referer with the derived HTTPS origin; it
rewrites Origin to the exact derived origin before FastAPI validates it. If the
browser sends the public Origin directly, the rewrite does not run and FastAPI
still expects that same exact public Origin.

## Dashboard interaction scope

- Navigation switches among Overview, Markets, Intelligence, owner Portfolio,
  owner Audit, and Customer Account. Search selects supported markets or pages.
- The asset selector and Market/Limit order-type buttons update local preview
  state only. Buy/Sell remain disabled with an order-submission explanation.
- Chart interval selection now requests validated Binance REST candle history
  for 1m/5m/15m/1h/4h/1d and merges live 1m updates. Loading and error states
  are shown; history is unavailable when the provider request fails.
- Workspace, notifications, and display settings popovers are implemented;
  only one workspace is configured. Display density is saved in browser local
  storage.
- Owner enrollment, cycle actions, baseline changes, cycle evidence disclosure,
  cycle report export, and revocation are implemented. Customer registration,
  sign-in, sign-out, balance adjustment, account refresh, and cycle requests
  are implemented.
- Discovery has functional token filtering, liquidity/volume/price/address
  sorting, direction toggle, pagination, and empty results. Customers can run
  account-isolated discovery/market/safety-only cycles and inspect token
  details and retained safety evidence.
- Customer-selected paper orders use an authenticated, CSRF-protected,
  idempotent endpoint that reruns discovery, strategy, safety, RiskCommand,
  portfolio valuation, and independent quote checks against that customer's
  ledger. The client refreshes portfolio, positions, and trade history after
  completion. UNKNOWN or incomplete evidence blocks execution.
- Customer and owner position/trade/history views support token/status filters
  and pagination for larger result sets. Owner cycle history filters and
  paginates its latest retained 100 rows.
- The overview Buy/Sell buttons remain disabled and clearly describe local
  preview only. Order-book and recent exchange trades are not connected. No
  three-dot menus are present in the React dashboard.
- Component-level browser interaction tests remain blocked because no
  computer-use/browser tool, browser executable, or DOM testing runtime is
  available in this session. API, business-logic, and backend workflow tests
  cover the implemented interactions instead.
- Small-screen navigation now scrolls horizontally rather than forcing all
  labels into the viewport. This CSS change has a production build check but no
  real-device/browser verification.

## Telegram

Public status, market, discovery and safety commands perform read-only backend
requests. The bot checks Telegram administrator IDs before private commands,
then requires an already authenticated owner session. Owner password login is
retired and the bot has no device-pairing flow, so standalone private admin
commands are **INCOMPLETE** and fail closed. A separate, narrowly scoped bot
authentication design is required before they can be enabled. Planned design:
an authenticated owner issues a short-lived one-use code stored as a hash; an
allowlisted Telegram user redeems it; the owner can list and revoke the link;
private reads require the linked ID plus a separate server-to-server
credential. The bot must remain read-only and unable to trigger cycles or
orders. This is design-only: no code is issued, and the owner UI and service
credential are not implemented. `.env.example` leaves `TELEGRAM_ADMIN_IDS`
empty; deployments must explicitly set an administrator allowlist.

## Verification record

Latest recorded local checks:

- Python: final full run reported 409 passed, 2 skipped.
- Frontend Node tests: all 7 test files passed, including chart history, customer, owner, dashboard logic, and Vite proxy tests.
- ESLint: passed.
- Vite production build: passed.
- Python compilation and `git diff --check`: passed.
- Dependency consistency: `python -m pip check` and `npm ls --depth=0` passed.
- Paper-only configuration check: `live` rejected; current mode is `paper`.
- Security repair: removed a prefilled administrator ID from `.env.example`;
  the setting is now empty by default and a regression test prevents the
  template from granting Telegram administrator access. The private `.env`
  and running allowlist were not changed.
- Secret-pattern scan of source found no credential value. One broad assignment-pattern match is the safe code reference `JupiterSwapQuoteClient(api_key=settings.jupiter_api_key)` in `main.py`, not a literal secret. `.env`, databases, and backups were excluded from source scanning. `.env` was loaded in memory for the read-only Jupiter and Telegram checks; its content and credential values were not printed.
- Read-only live provider checks: Solana RPC and RugCheck integration tests passed (2); DexScreener returned 26 valid Solana profiles; Jupiter quote-only request passed after fee reconciliation repair; Binance REST ticker validation passed.
- The live Jupiter response exposed a provider contract detail: route-plan output is gross while top-level `outAmount` is net of the declared 2 bps platform fee. Adapter validation now reconciles only that explicit fee, and tests reject excess or inconsistent fee adjustments.
- A temporary real Vite/FastAPI localhost smoke passed enrollment, cookie attributes, protected reads, cross-origin and CSRF rejection, logout, and revocation using synthetic browser headers and a disposable database.
- A final read-only live Jupiter quote passed the stricter fee metadata validation (2 bps declared, 114 output units reconciled); the response contained no transaction payload.
- Customer backend journey tests use isolated temporary account databases. They cover registration/session persistence, two-account isolation, customer-scoped discovery/safety cycle persistence, idempotency, an absent-current-discovery block, and a clearly mocked provider journey through PASS safety, RiskCommand APPROVE, and a paper fill.
- Final read-only SQLite `integrity_check` returned `ok` for all four repository databases. The active customer store remained empty; the separate unused customer database remained intact; no owner device or enrollment code was currently active. The paper ledger still contained a 2,000 USD starting/cash balance, no positions/trades, and 2 retained reports. Database permissions were `0600`.
- Live execution configuration remains `paper` and `PaperTradeExecutor.LIVE_EXECUTION_ENABLED` remains `False`. No Vite, Uvicorn, Chromium, or Telegram service process was left running.

Additional live service smoke completed on 2026-12-13:

- FastAPI and Vite were started as real processes on loopback. The backend used
  a disposable working directory under `/tmp`; the Vite smoke config, test
  accounts, their ledgers, and reports were removed after shutdown. Startup
  and shutdown both completed.
- The Vite-served dashboard document, transformed React entry, and `/api`
  proxy returned HTTP 200. Twelve HTTP workflow checks passed: isolated
  registration for two accounts, session restoration, portfolio identity
  bound to each session despite a different `customer_id` query parameter,
  empty discovery, logout, selective session revocation, unauthorized-read
  rejection, and login. These were HTTP checks, not browser interaction tests.
- The proxied market WebSocket handshake succeeded and delivered a live
  `SOLUSDT` ticker event. Binance REST returned three BTCUSDT 1-minute candles;
  unsupported symbol and interval requests both returned 422.
- A real customer-scoped DexScreener intelligence cycle completed and retained
  seven discovered tokens. Across those records, mint and freeze authority
  checks passed 7/7, Token-2022 extension checks passed 1 and were UNKNOWN for
  6, and honeypot plus LP evidence remained UNKNOWN for all 7. Overall token
  safety therefore remained UNKNOWN; the provider evidence did not authorize
  execution.
- A selected-token paper-order request was made for one live-discovered
  candidate in the disposable account. The cycle completed with
  `NOT_A_BUY_CANDIDATE`, `executed_count=0`, no positions or trades, and the
  account's simulated cash and starting balance unchanged at $631. This
  request stopped at strategy candidacy and did not exercise the live UNKNOWN
  safety gate. Automated tests cover that gate and a separately mocked,
  RiskCommand-approved paper fill. No real order was filled.
- A direct read-only Jupiter quote passed validation with a declared 2 bps
  fee and no transaction payload. Telegram `getMe` returned HTTP 200; no
  message was sent and polling did not start.
- No browser executable, browser automation tool, or DOM test runtime was
  available. The actual page DOM, browser console, visual/responsive layout,
  pointer and keyboard controls, and browser-origin owner enrollment request
  were not inspected. The live Codespaces owner-enrollment 403 remains
  unresolved and must not be called fixed based on the local HTTP smoke.

The customer selected-order backend tests use mocked providers for an approved
paper fill. The live selected-token request stopped before safety and risk
approval, so no real-provider paper fill has been verified.

## Run locally

From the repository root, install backend dependencies and start FastAPI:

```sh
python -m pip install -r requirements.txt
uvicorn main:app --reload --host 0.0.0.0 --port 8000
```

In a second terminal:

```sh
cd frontend
npm ci
npm run dev -- --host 0.0.0.0
```

Open the Vite dashboard on port 5173 (the forwarded Codespaces URL when using
Codespaces). The backend's paper account is persistent; do not change
`PAPER_STARTING_BALANCE` without reviewing the existing balance reconciliation
behavior first. Owner pairing codes are created only by an explicit terminal
command when appropriate:

```sh
python -m api.owner_device_cli issue-code
```

The optional Telegram polling process is separate:

```sh
python telegram_bot.py
```

## Remaining work

1. Capture the real owner-enrollment request Origin, Fetch Metadata, Referer,
   status, response body, and cookie behavior in a browser; repair the exact
   failing layer without weakening origin or CSRF checks.
2. Exercise registration, login, reload persistence, logout, and cross-account
   attempts in a real browser using disposable test accounts.
3. Test all visible dashboard controls and mobile/tablet/desktop layouts in a
   browser; current frontend tests cover logic/API modules, not DOM interaction.
4. Repeat an actual selected-token paper order through safety, RiskCommand,
   independent quote validation, and a paper fill only when live market data
   produces a genuine candidate that passes every gate. Current live data
   left all seven discovered safety records UNKNOWN and the selected request
   stopped before the safety and risk stages.
5. Continue live safety-provider verification until complete, current
   honeypot, LP, and token-extension evidence is available; UNKNOWN must keep
   blocking execution.
6. Decide whether and how Telegram can receive a dedicated, revocable,
   least-privilege backend identity without sharing the owner's browser session.
7. Establish production migration, backup, restore, rate-limit and deployment
   procedures before exposing customer data publicly.
