# Dashboard control inventory

Scope: React dashboard in `frontend/src/App.jsx` and
`frontend/src/components/`. This records actual implemented behavior. The
session has no browser or DOM interaction runner, so unit, API, and live
service HTTP checks do not imply a real-browser click-through.

Live service smoke on 2026-12-13 started Vite and FastAPI with a disposable
backend directory and confirmed the dashboard document, transformed React
entry, `/api` proxy, 12 customer/API HTTP checks, the proxied market WebSocket,
and read-only Binance candles. It also ran a real customer intelligence cycle
and a selected-token paper-order request in a disposable account. No real
browser DOM, console, responsive viewport, or pointer/keyboard interaction was
available. The exact provider results and paper-order limit are recorded in
[PROJECT_STATUS.md](PROJECT_STATUS.md).

| Component/location | Control and expected action | Actual implementation / API dependency | Verification |
|---|---|---|---|
| `App.jsx` top navigation | Switch Overview, Markets, Intelligence, Portfolio, Audit, Customer Account | Updates active page; private owner data remains behind owner session | Dashboard logic tests cover searchable page destinations; no DOM click test |
| `App.jsx` market ticker and asset selector | Select supported BTC/ETH/SOL market | Updates selected market and market preview from cached API/WebSocket data | Existing dashboard logic tests cover supported symbols and snapshot merging |
| `App.jsx` Refresh dashboard data | Reload read-only backend data | Calls `useDashboardApi.refreshAll()` for `/api/status`, `/api/market`, `/api/discovery`, `/api/safety`, `/api/agents`, `/api/intelligence-cycle` | Dashboard API tests cover response envelopes, errors, stale state |
| `App.jsx` chart interval selector | Select 1m/5m/15m/1h/4h/1d | Requests `/api/candles` for selected supported symbol and interval; 1m merges REST history with live WebSocket updates | `marketApi.test.js`, `dashboardLogic.test.js`, `test_read_only_api.py`; no browser chart rendering test |
| `App.jsx` overview order preview | Choose market/limit, enter amount/risk | Updates local preview only; buy/sell buttons remain disabled and labeled unavailable | `dashboardLogic.test.js` validates calculation and invalid inputs; disabled state inspected in source |
| `App.jsx` workspace dropdown | Open/close Main Workspace choice | Only configured workspace; selecting it closes the menu | No component DOM test; only one option is rendered |
| `App.jsx` Search popover | Open, type, clear, select market/page, close | Search filters configured dashboard destinations and changes page/market | `dashboardLogic.test.js` covers search results; no DOM popover test |
| `App.jsx` Notifications popover | View backend/feed status and close | Reads existing resource state and WebSocket status; no mutation | Source inspection; no notification feed is claimed |
| `App.jsx` Display settings | Toggle compact market strip and close | Saves a display-only preference in browser local storage | Source inspection; no browser storage test |
| `DashboardApiPanels.jsx` discovery | Filter, sort by liquidity/volume/price/address, reverse order, page, view indexed pool details | Operates on retained `/api/discovery` data; does not trigger a provider request | `dashboardLogic.test.js` covers filtering/sort/page; no DOM interaction test |
| `DashboardApiPanels.jsx` safety | Inspect latest retained safety rows | Read-only retained report; UNKNOWN remains visible; no per-token live request | Backend safety projection tests; no DOM interaction test |
| `OwnerDashboard.jsx` enrollment | Enter one-time code and register browser | `POST /api/auth/enroll`; same-origin and CSRF protections apply | Owner auth backend tests and synthetic Vite proxy smoke; real browser `403` remains unresolved |
| `OwnerDashboard.jsx` owner actions | Run intelligence/paper cycles, apply configured baseline, revoke device | Calls owner APIs; mutation buttons disable during submissions and baseline change is confirmed | `ownerApi.test.js`, owner auth backend tests; no owner browser click-through |
| `OwnerDashboard.jsx` cycle details/history | Expand evidence; filter cycle ID/type/status; paginate; download JSON | Native `<details>`, local filtering/pagination, owner report export link | Backend report/export tests; no DOM click-through |
| `DashboardApiPanels.jsx` owner portfolio | Filter positions/trades and paginate trade history | Uses owner portfolio snapshot, latest 100 trade records, no write action | Backend read-only route tests; dashboard logic is source-inspected |
| `CustomerAccount.jsx` registration/login | Submit credentials or toggle registration mode | Calls customer auth APIs; secure same-origin session cookie and CSRF token | Customer account backend tests cover isolated registration, login, session persistence, CSRF, logout; customer API transport tests |
| `CustomerAccount.jsx` account actions | Refresh, update audited baseline, run account-wide paper cycle, sign out | Authenticated customer APIs; paper cycle uses customer ledger and RiskCommand; sign-out revokes session | Customer account backend tests; customer API transport tests |
| `CustomerAccount.jsx` discovery | Start discovery/market/safety-only cycle | `POST /api/customer/intelligence-cycle`; saves report to that customer's ledger and reports `trading_executed=false` | Isolated backend test covers report persistence, idempotent replay, and customer separation |
| `CustomerAccount.jsx` token list/details | Filter and paginate discoveries; select token and inspect retained pool/safety/strategy/risk evidence | Uses this customer's retained discovery report; token detail opens inline | Discovery business-logic tests and backend projection tests; no DOM click-through |
| `CustomerAccount.jsx` selected-token paper order | Request paper order for selected mint | `POST /api/customer/paper-order`; server reruns discovery, strategy, safety, RiskCommand, valuation, independent quote, and customer-ledger paper execution | Backend tests cover current-discovery block, changed-payload idempotency rejection, and a fully mocked approved paper order |
| `CustomerAccount.jsx` paper trade history | Filter by token/side/status and paginate | Reads authenticated customer portfolio and refreshes after order completion | Customer isolation/persistence tests; no DOM click-through |
| `App.jsx` Telegram link | Open configured public bot URL in a new tab | External link only; does not authenticate or run a command | Link attributes source-inspected; provider `getMe` passed, but the dashboard link itself was not opened in a browser |
| Dashboard-wide three-dot menus | No such control is present | No menu behavior is claimed | Source search confirmed no three-dot menu component/icon |

Native title attributes on market/token addresses provide browser tooltips.
Loading/error/empty states are rendered by resource notices and the customer
session/discovery/order flows. Actual keyboard, pointer, responsive visual,
and browser-console/network verification still requires a human or an enabled
browser tool.
