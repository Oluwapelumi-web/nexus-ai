# nexus-ai
Autonomous multi-agent cryptocurrency intelligence and paper-trading platform.

## Paper portfolio starting balance

Set `PAPER_STARTING_BALANCE` in the backend `.env` file to configure the default
starting balance for new paper accounts. The default is `2000`. Customers may
choose a different simulated starting balance when registering and update their
own account through the authenticated Customer Account page.

Restart the backend after changing this setting so the central settings object
loads the new value. Existing empty portfolios reconcile their starting balance
and cash to the new setting at startup, with an audit record. Active portfolios
retain their persisted values until the owner explicitly applies the configured
balance from the authenticated Portfolio dashboard. That adjustment changes
paper cash by the baseline difference, preserves trade history and daily P&L,
and is recorded separately from trading profit and deposits. The authenticated
portfolio API reports configured and persisted balances separately. Customer
identity and session records live in `data/customer_accounts/`; each customer
paper ledger is stored in a separate file under `data/customer_portfolios/` with
restrictive filesystem permissions. Customer cookies and owner cookies use
separate session stores.

Customer registration, authentication, paper portfolio reads, performance reads,
and starting-balance updates are available. Each customer may run an isolated
discovery/market/safety cycle that never trades, then request a selected-token
paper order. The selected-token endpoint reruns discovery, strategy, token
safety, portfolio valuation, RiskCommand, and an independent execution quote
against that customer's ledger. UNKNOWN safety, missing data, risk rejection,
or a token absent from current discovery blocks execution. An explicit
account-wide paper cycle remains available too. NEXUS does not connect wallets,
sign, submit, or broadcast chain transactions; these app orders are simulation
records only.

## Run locally

From the repository root, install backend dependencies and start the API:

```sh
python -m pip install -r requirements.txt
uvicorn main:app --reload --host 0.0.0.0 --port 8000
```

In a second terminal, start the React dashboard:

```sh
cd frontend
npm ci
npm run dev -- --host 0.0.0.0
```

The Vite development server proxies `/api` to `127.0.0.1:8000`. In Codespaces,
open the forwarded port 5173 URL. Owner enrollment is a one-time terminal
operation when no owner device is active:

```sh
python -m api.owner_device_cli issue-code
```

Enter the displayed code in the Owner screen before it expires. Do not issue a
new code or revoke a device to troubleshoot a browser request; first inspect
the request's Origin, Fetch Metadata, Referer, and backend response. The CLI
will refuse to issue a code while an owner device is active.

Telegram runs as a separate polling process when configured:

```sh
python telegram_bot.py
```

Telegram commands are read-only. Public status and market commands are
available when the backend is reachable. Private commands currently require a
configured Telegram administrator ID and an existing owner session. The
polling process has no owner-device pairing mechanism, and password login is
disabled, so private commands remain unavailable in the standalone bot. The
remaining design is an owner-session-issued one-time link code, stored only as
a hash, redeemed by an allowlisted Telegram account, and revocable from the
owner dashboard. Private bot reads would also require a separate
server-to-server credential and linked Telegram identity check. No code or
credential is issued by the current implementation.

## Checks

```sh
python -m pytest -q
python -m compileall -q api agents market_data config main.py telegram_bot.py dashboard
cd frontend && npm test && npm run lint && npm run build
```

The automated provider tests use fakes; they do not verify live DexScreener,
Jupiter, Binance, Solana RPC, or Telegram connectivity. Live owner enrollment
also requires a browser session on the forwarded dashboard origin.
