import { useCallback, useEffect, useMemo, useState } from 'react'
import {
  CustomerApiError,
  getCustomerDiscovery,
  getCustomerPaperCycle,
  getCustomerPortfolio,
  getCustomerSession,
  loginCustomer,
  logoutCustomer,
  registerCustomer,
  runCustomerPaperOrder,
  runCustomerPaperCycle,
  runCustomerIntelligenceCycle,
  setCustomerStartingBalance,
} from '../api/customerApi'
import { filterSortPage, getPrimaryDiscoveryPool } from '../dashboardLogic'

const money = (value) => Number.isFinite(value)
  ? new Intl.NumberFormat('en-US', { style: 'currency', currency: 'USD' }).format(value)
  : 'Unavailable'

export default function CustomerAccount() {
  const [session, setSession] = useState({ status: 'checking', csrfToken: null })
  const [portfolio, setPortfolio] = useState(null)
  const [cycle, setCycle] = useState(null)
  const [customerDiscovery, setCustomerDiscovery] = useState(null)
  const [customerDiscoveryStatus, setCustomerDiscoveryStatus] = useState('checking')
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [startingBalance, setStartingBalance] = useState('')
  const [registerMode, setRegisterMode] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState(null)
  const [notice, setNotice] = useState(null)
  const [selectedToken, setSelectedToken] = useState(null)
  const [tokenQuery, setTokenQuery] = useState('')
  const [tokenPage, setTokenPage] = useState(1)
  const [tradeQuery, setTradeQuery] = useState('')
  const [tradePage, setTradePage] = useState(1)
  const [orderReport, setOrderReport] = useState(null)

  const refreshPortfolio = useCallback(async () => {
    const result = await getCustomerPortfolio()
    setPortfolio(result)
    setStartingBalance(String(result.configured_starting_balance_usd ?? ''))
    return result
  }, [])

  useEffect(() => {
    let active = true
    getCustomerSession().then(async (result) => {
      if (!active) return
      if (!result.authenticated) {
        setSession({ status: 'signed_out', csrfToken: null, email: null })
        return
      }
      setSession({ status: 'authenticated', csrfToken: result.csrf_token, email: result.email })
      try {
        const [data, cycleData, discoveryData] = await Promise.all([
          getCustomerPortfolio(), getCustomerPaperCycle(),
          getCustomerDiscovery().catch(() => ({ status: 'unavailable', data: null })),
        ])
        if (active) {
          setPortfolio(data)
          setCycle(cycleData?.data ?? null)
          setCustomerDiscovery(discoveryData?.data ?? null)
          setCustomerDiscoveryStatus(discoveryData?.status ?? 'unavailable')
          setStartingBalance(String(data.configured_starting_balance_usd ?? ''))
        }
      } catch {
        if (active) setError('Customer portfolio could not be loaded.')
      }
    }).catch(() => {
      if (active) {
        setSession({ status: 'unavailable', csrfToken: null })
        setError('Customer account service is unavailable.')
      }
    })
    return () => { active = false }
  }, [])

  async function submitCredentials(event) {
    event.preventDefault()
    setBusy(true)
    setError(null)
    setNotice(null)
    try {
      const result = registerMode
        ? await registerCustomer(email, password, Number(startingBalance))
        : await loginCustomer(email, password)
      setSession({ status: 'authenticated', csrfToken: result.csrf_token, email: result.email })
      setPassword('')
      await refreshPortfolio()
      const [cycleData, discoveryData] = await Promise.all([
        getCustomerPaperCycle(), getCustomerDiscovery().catch(() => ({ status: 'unavailable', data: null })),
      ])
      setCycle(cycleData?.data ?? null)
      setCustomerDiscovery(discoveryData?.data ?? null)
      setCustomerDiscoveryStatus(discoveryData?.status ?? 'unavailable')
    } catch (requestError) {
      setError(requestError instanceof CustomerApiError
        ? requestError.message : 'Customer account request failed.')
    } finally {
      setBusy(false)
    }
  }

  async function saveStartingBalance(event) {
    event.preventDefault()
    const next = Number(startingBalance)
    if (!Number.isFinite(next) || next <= 0) {
      setError('Starting balance must be a positive amount.')
      return
    }
    const current = portfolio?.configured_starting_balance_usd
    const delta = next - current
    if (Math.abs(delta) > 0.000001 && !globalThis.confirm(
      `Change this paper account's cash baseline by ${money(delta)}? The adjustment is recorded separately from trading P&L.`,
    )) return
    setBusy(true)
    setError(null)
    setNotice(null)
    try {
      const result = await setCustomerStartingBalance(session.csrfToken, next)
      await refreshPortfolio()
      setNotice(result.status === 'adjusted' ? 'Paper account baseline updated and audited.' : 'Paper account already uses this balance.')
    } catch (requestError) {
      setError(requestError instanceof CustomerApiError
        ? requestError.message : 'Paper account balance could not be updated.')
    } finally {
      setBusy(false)
    }
  }

  async function signOut() {
    setBusy(true)
    try {
      await logoutCustomer(session.csrfToken)
      setSession({ status: 'signed_out', csrfToken: null, email: null })
      setPortfolio(null)
      setCycle(null)
      setCustomerDiscovery(null)
      setCustomerDiscoveryStatus('signed_out')
      setSelectedToken(null)
      setOrderReport(null)
      setNotice(null)
      setError(null)
    } catch {
      setError('Sign out could not be confirmed.')
    } finally {
      setBusy(false)
    }
  }

  async function reloadAccount() {
    setBusy(true)
    setError(null)
    try {
      await refreshPortfolio()
      const [cycleData, discoveryData] = await Promise.all([
        getCustomerPaperCycle(), getCustomerDiscovery().catch(() => ({ status: 'unavailable', data: null })),
      ])
      setCycle(cycleData?.data ?? null)
      setCustomerDiscovery(discoveryData?.data ?? null)
      setCustomerDiscoveryStatus(discoveryData?.status ?? 'unavailable')
    } catch {
      setError('Customer account data could not be refreshed.')
    } finally {
      setBusy(false)
    }
  }

  async function runPaperCycle() {
    setBusy(true)
    setError(null)
    setNotice(null)
    try {
      const idempotencyKey = globalThis.crypto?.randomUUID?.()
      if (!idempotencyKey) throw new Error('Secure cycle request identifiers are unavailable.')
      const result = await runCustomerPaperCycle(session.csrfToken, idempotencyKey)
      setCycle(result.data ?? null)
      await refreshPortfolio()
      const executed = result.data?.executed_count ?? 0
      setNotice(executed > 0
        ? `Paper cycle complete. ${executed} paper trade(s) recorded.`
        : `Paper cycle complete with ${result.data?.blocked_count ?? 0} blocked candidate(s).`)
    } catch (requestError) {
      setError(requestError instanceof CustomerApiError
        ? requestError.message : 'Customer paper cycle could not be completed.')
    } finally {
      setBusy(false)
    }
  }

  async function runDiscovery() {
    setBusy(true)
    setCustomerDiscoveryStatus('loading')
    setError(null)
    setNotice(null)
    try {
      const idempotencyKey = globalThis.crypto?.randomUUID?.()
      if (!idempotencyKey) throw new Error('Secure discovery request identifiers are unavailable.')
      const result = await runCustomerIntelligenceCycle(session.csrfToken, idempotencyKey)
      setCustomerDiscovery(result.data ?? null)
      setCustomerDiscoveryStatus('available')
      setNotice(result.data?.results?.length
        ? `Discovery and safety assessment completed for ${result.data.results.length} token(s). No trading was requested.`
        : 'Discovery completed without retained token records. No trading was requested.')
    } catch (requestError) {
      setCustomerDiscoveryStatus('unavailable')
      setError(requestError instanceof CustomerApiError ? requestError.message : 'Customer discovery could not be completed.')
    } finally {
      setBusy(false)
    }
  }

  const data = portfolio?.data ?? {}
  const discoveryRecords = useMemo(() => (customerDiscovery?.results ?? []).flatMap((item) => {
    const discovered = item?.discovery_record
    if (!discovered || !item.token_address) return []
    return [{
      token_address: item.token_address,
      status: item.status,
      pool_inventory: discovered.pool_inventory,
      market_analysis: item.stages?.market_analysis,
      safety_assessment: item.stages?.token_safety,
      strategy: item.stages?.strategy,
      risk_decision: item.stages?.risk,
    }]
  }), [customerDiscovery])
  const tokenPageData = useMemo(() => filterSortPage(discoveryRecords, {
    query: tokenQuery, sort: 'liquidity', direction: 'desc', page: tokenPage, pageSize: 6,
  }), [discoveryRecords, tokenQuery, tokenPage])
  const trades = useMemo(() => {
    const query = tradeQuery.trim().toLocaleLowerCase()
    return (Array.isArray(data.trade_history) ? [...data.trade_history].reverse() : []).filter((trade) => (
      !query || `${trade.token_address ?? ''} ${trade.side ?? ''} ${trade.status ?? ''}`.toLocaleLowerCase().includes(query)
    ))
  }, [data.trade_history, tradeQuery])
  const tradePageCount = Math.max(1, Math.ceil(trades.length / 5))
  const actualTradePage = Math.min(tradePage, tradePageCount)
  const visibleTrades = trades.slice((actualTradePage - 1) * 5, actualTradePage * 5)
  const selectedSafety = selectedToken?.safety_assessment
  const latestOrderToken = orderReport?.results?.find((item) => item.token_address === selectedToken?.token_address)
  const latestTokenSafety = orderReport ? latestOrderToken?.stages?.token_safety : selectedSafety
  const safetyChecks = latestTokenSafety?.checks && typeof latestTokenSafety.checks === 'object'
    ? Object.entries(latestTokenSafety.checks)
    : []
  const latestRiskReasons = Array.isArray(latestOrderToken?.stages?.risk?.reasons)
    ? latestOrderToken.stages.risk.reasons
    : Array.isArray(selectedToken?.risk_decision?.reasons)
      ? selectedToken.risk_decision.reasons
      : []

  async function requestPaperOrder() {
    if (!selectedToken || !portfolio || busy) return
    setBusy(true)
    setError(null)
    setNotice(null)
    setOrderReport(null)
    try {
      const idempotencyKey = globalThis.crypto?.randomUUID?.()
      if (!idempotencyKey) throw new Error('Secure order request identifiers are unavailable.')
      const result = await runCustomerPaperOrder(session.csrfToken, selectedToken.token_address, idempotencyKey)
      setOrderReport(result.data ?? null)
      setCycle(result.data ?? null)
      await refreshPortfolio()
      const execution = result.data?.results?.find((item) => item.token_address === selectedToken.token_address)?.stages?.execution
      setNotice(execution
        ? `Risk-approved paper order recorded for ${selectedToken.token_address}.`
        : 'No paper order was recorded. Fresh discovery, safety, strategy, risk, or quote checks did not approve execution.')
    } catch (requestError) {
      setError(requestError instanceof CustomerApiError ? requestError.message : 'Paper order request could not be completed.')
    } finally {
      setBusy(false)
    }
  }

  if (session.status === 'checking') return <section className="panel owner-login-panel">Checking customer session…</section>
  if (session.status !== 'authenticated') return (
    <section className="panel owner-login-panel customer-account-panel">
      <div className="panel-heading"><h2>{registerMode ? 'Create a paper account' : 'Customer sign in'}</h2><span className="demo-tag">PAPER ONLY · NO WALLET</span></div>
      <p className="api-small-note">Customer accounts keep independent simulated portfolios. NEXUS does not request wallets, private keys, seed phrases, deposits, or real transactions.</p>
      {error && <p className="api-resource-note api-resource-unavailable" role="alert">{error}</p>}
      <form className="owner-login-form" onSubmit={submitCredentials}>
        <label htmlFor="customer-email">Email</label>
        <input id="customer-email" type="email" autoComplete="email" value={email} onChange={(event) => setEmail(event.target.value)} required />
        <label htmlFor="customer-password">Password</label>
        <input id="customer-password" type="password" autoComplete={registerMode ? 'new-password' : 'current-password'} value={password} onChange={(event) => setPassword(event.target.value)} minLength={registerMode ? 12 : undefined} required />
        {registerMode && <>
          <label htmlFor="customer-starting-balance">Simulated starting balance (USD)</label>
          <input id="customer-starting-balance" type="number" min="0.01" step="0.01" value={startingBalance} onChange={(event) => setStartingBalance(event.target.value)} required />
        </>}
        <button type="submit" disabled={busy || session.status === 'unavailable'}>{busy ? 'Please wait…' : registerMode ? 'Create paper account' : 'Sign in'}</button>
      </form>
      <button className="owner-logout-button" type="button" onClick={() => { setRegisterMode((value) => !value); setError(null) }}>
        {registerMode ? 'Already registered? Sign in' : 'Create a customer account'}
      </button>
    </section>
  )

  const cycleResults = Array.isArray(cycle?.results) ? cycle.results : []
  const approvedCount = cycleResults.filter((item) => item.stages?.risk?.decision === 'APPROVE').length
  const rejectedCount = cycleResults.filter((item) => (
    item.stages?.risk?.decision === 'REJECT' || item.status === 'BLOCKED' || item.status === 'RISK_REJECTED'
  )).length
  const openPositions = Array.isArray(data.open_positions) ? data.open_positions : []
  return (
    <section className="panel owner-cycle-results customer-account-panel">
      <div className="panel-heading">
        <div><h2>Your paper account</h2><small>{session.email} · independent simulated ledger</small></div>
        <div className="customer-account-actions">
          <button className="owner-logout-button" type="button" disabled={busy} onClick={reloadAccount}>Refresh account</button>
          <button className="owner-logout-button" type="button" disabled={busy} onClick={signOut}>Sign out</button>
        </div>
      </div>
      {error && <p className="api-resource-note api-resource-unavailable" role="alert">{error}</p>}
      {notice && <p className="api-resource-note" role="status">{notice}</p>}
      {!portfolio && <p className="api-empty-text" role="status">{error ? 'Account actions are disabled until account data loads.' : 'Loading your isolated paper account…'}</p>}
      <div className="api-metric-grid">
        <div><span>Starting balance</span><strong>{money(data.starting_balance_usd)}</strong></div>
        <div><span>Available cash</span><strong>{money(data.cash_balance_usd)}</strong></div>
        <div><span>Equity</span><strong>{money(data.equity_usd)}</strong><small>{data.equity_status ?? 'valuation unavailable'}</small></div>
        <div><span>Realized P&amp;L</span><strong>{money(data.realized_pnl_usd)}</strong></div>
        <div><span>Unrealized P&amp;L</span><strong>{money(data.unrealized_pnl_usd)}</strong></div>
        <div><span>Fees paid</span><strong>{money(data.fees_paid_usd)}</strong></div>
        <div><span>Daily P&amp;L</span><strong>{money(data.daily_pnl_usd)}</strong></div>
        <div><span>Open positions</span><strong>{Array.isArray(data.open_positions) ? data.open_positions.length : 0}</strong></div>
      </div>
      <form className="owner-login-form" onSubmit={saveStartingBalance}>
        <label htmlFor="customer-update-balance">Your configured simulated starting balance (USD)</label>
        <input id="customer-update-balance" type="number" min="0.01" step="0.01" value={startingBalance} onChange={(event) => setStartingBalance(event.target.value)} required />
        <button type="submit" disabled={busy || !portfolio}>{busy ? 'Saving…' : 'Save paper balance'}</button>
      </form>
      <div className="panel-heading customer-cycle-heading">
        <div><h3>Paper-trading cycle</h3><small>Uses this account's balance and isolated ledger. Provider data and all safety and risk gates are required.</small></div>
        <button type="button" disabled={busy || !portfolio} onClick={runPaperCycle}>{busy ? 'Cycle running…' : 'Run paper cycle'}</button>
      </div>
      {cycle && <div className="api-resource-card" aria-live="polite">
        <strong>Latest cycle: {cycle.status ?? 'UNKNOWN'}</strong>
        <span>{cycleResults.length} opportunities · {approvedCount} risk approved · {rejectedCount} rejected · {cycle.executed_count ?? 0} paper orders</span>
        <small>Last successful data refresh: {data.last_successful_data_refresh_at ?? cycle.last_successful_data_refresh_at ?? 'Unavailable'}</small>
        {cycleResults.filter((item) => item.status === 'BLOCKED' || item.status === 'RISK_REJECTED').slice(0, 5).map((item, index) => {
          const reasons = item.stages?.risk?.reasons ?? item.reason
          return <small key={`${item.token_address ?? 'candidate'}-${index}`}>
            {item.token_address ?? 'Candidate'}: {Array.isArray(reasons) ? reasons.join(', ') : reasons ?? item.blocked_at ?? 'blocked'}
          </small>
        })}
        {cycleResults.filter((item) => item.stages?.execution).map((item) => (
          <small key={`order-${item.stages.execution.order_id ?? item.token_address}`}>
            Paper order {item.stages.execution.status ?? 'recorded'}: {item.token_address} · {money(item.stages.execution.total_cost_usd)} total cost
          </small>
        ))}
      </div>}
      <div className="api-subsection customer-discovery">
        <div className="panel-heading"><div><h3>Token discovery</h3><small>Runs indexed discovery, market analysis and safety checks for this customer account. Discovery does not trade.</small></div><button type="button" disabled={busy || !portfolio} onClick={runDiscovery}>{busy ? 'Checking…' : 'Discover and assess tokens'}</button></div>
        {customerDiscoveryStatus === 'loading' || customerDiscoveryStatus === 'checking' ? <p className="api-empty-text" role="status">Loading customer discovery report…</p> : null}
        {customerDiscoveryStatus === 'unavailable' && <p className="api-resource-note api-resource-stale" role="status">Customer discovery service or report is unavailable. Retry discovery when the service is available.</p>}
        {customerDiscoveryStatus === 'not_yet_run' && <p className="api-empty-text">No customer discovery report is stored yet. Run discovery to inspect current indexed tokens and safety evidence.</p>}
        {customerDiscoveryStatus === 'available' && discoveryRecords.length === 0 && <p className="api-empty-text">The completed discovery cycle retained no indexed token records.</p>}
        {discoveryRecords.length > 0 && <>
          <div className="table-controls"><label>Filter discovered tokens <input type="search" value={tokenQuery} onChange={(event) => { setTokenQuery(event.target.value); setTokenPage(1) }} placeholder="Name, symbol, address, DEX" /></label><span>{tokenPageData.total} result(s)</span></div>
          {tokenPageData.items.length === 0 ? <p className="api-empty-text">No tokens match this filter.</p> : <div className="customer-token-list">
            {tokenPageData.items.map((record) => {
              const pool = getPrimaryDiscoveryPool(record)
              const selected = selectedToken?.token_address === record.token_address
              return <button type="button" className={`customer-token-option${selected ? ' selected' : ''}`} key={record.token_address} aria-pressed={selected} onClick={() => { setSelectedToken(record); setOrderReport(null) }}>
                <span><strong>{pool?.token_symbol || 'Unknown token'}</strong><small>{pool?.token_name || record.token_address}</small></span>
                <span><small>Liquidity</small><strong>{money(pool?.liquidity_usd)}</strong></span>
                <span><small>Cycle status</small><strong>{record.status ?? 'UNKNOWN'}</strong></span>
              </button>
            })}
          </div>}
          {tokenPageData.total > 0 && <div className="table-pagination"><span>Page {tokenPageData.page} of {tokenPageData.pageCount}</span><button type="button" disabled={tokenPageData.page <= 1} onClick={() => setTokenPage((value) => value - 1)}>Previous</button><button type="button" disabled={tokenPageData.page >= tokenPageData.pageCount} onClick={() => setTokenPage((value) => value + 1)}>Next</button></div>}
        </>}
        {selectedToken && <article className="api-resource-card token-detail-card" aria-label="Selected token details">
          <strong>Token details · {getPrimaryDiscoveryPool(selectedToken)?.token_symbol || selectedToken.token_address}</strong>
          <small className="address-cell" title={selectedToken.token_address}>{selectedToken.token_address}</small>
          <small>Market snapshot: {money(selectedToken.market_analysis?.primary_pool?.price_usd)} · liquidity {money(selectedToken.market_analysis?.primary_pool?.liquidity_usd)} · source DexScreener indexed pools</small>
          <small>Latest retained safety assessment: {orderReport ? (latestOrderToken?.stages?.token_safety?.status ?? 'No fresh safety result retained') : (selectedToken.safety_assessment?.status ?? selectedSafety?.status ?? 'UNKNOWN / no retained assessment')}</small>
          {safetyChecks.length > 0 && <details className="cycle-evidence-details"><summary>Safety evidence · {safetyChecks.length} checks</summary>{safetyChecks.map(([name, check]) => <div className="cycle-check-line" key={name}><strong>{name.replaceAll('_', ' ')} · {check?.status ?? 'UNKNOWN'}</strong><small>{check?.reason ?? 'No reason retained.'}{check?.source ? ` · ${check.source}` : ''}</small></div>)}</details>}
          <small>Latest retained strategy: {latestOrderToken?.stages?.strategy?.signal ?? selectedToken.strategy?.signal ?? 'No strategy decision retained'} · score {latestOrderToken?.stages?.strategy?.score ?? selectedToken.strategy?.score ?? '—'}</small>
          <small>Latest retained risk decision: {latestOrderToken?.stages?.risk?.decision ?? selectedToken.risk_decision?.decision ?? 'No risk decision retained'}</small>
          {latestRiskReasons.map((reason, index) => <small key={`risk-${index}`}>{reason}</small>)}
          {latestOrderToken?.reason && <small>{latestOrderToken.reason}</small>}
          <button type="button" disabled={busy || !portfolio} onClick={requestPaperOrder}>{busy ? 'Checking safety and risk…' : 'Request risk-gated paper order'}</button>
          <small>The backend re-runs current discovery, safety, strategy, RiskCommand, portfolio valuation and independent quote checks for this token. A request can be blocked; prior assessments do not authorize an order.</small>
        </article>}
      </div>
      <div className="api-resource-card customer-trade-history">
        <strong>Paper trade history ({Array.isArray(data.trade_history) ? data.trade_history.length : 0})</strong>
        <label>Filter trades <input className="customer-token-filter" type="search" value={tradeQuery} onChange={(event) => { setTradeQuery(event.target.value); setTradePage(1) }} placeholder="Token, side or status" /></label>
        {visibleTrades.length === 0 ? <p className="api-empty-text">{trades.length === 0 ? 'No paper trades are recorded.' : 'No paper trades match this filter.'}</p> : visibleTrades.map((trade, index) => <small key={trade.order_id ?? `${trade.token_address}-${index}`}>
          {trade.side} {trade.token_address} · {money(trade.notional_usd)} · fees {money((trade.trading_fee_usd ?? 0) + (trade.network_fee_usd ?? 0))} · {trade.status} · {trade.filled_at ? new Date(trade.filled_at).toLocaleString() : 'time unavailable'}
        </small>)}
        {trades.length > 5 && <div className="table-pagination"><span>Page {actualTradePage} of {tradePageCount}</span><button type="button" disabled={actualTradePage <= 1} onClick={() => setTradePage((value) => value - 1)}>Previous</button><button type="button" disabled={actualTradePage >= tradePageCount} onClick={() => setTradePage((value) => value + 1)}>Next</button></div>}
      </div>
      {openPositions.length === 0 ? <p className="api-empty-text">No open paper positions.</p> : <div className="api-resource-card">
        <strong>Open paper positions</strong>
        {openPositions.map((position) => <small key={position.position_id}>
          {position.token_address} · {Number(position.quantity).toLocaleString()} tokens · entry {money(position.entry_price_usd)} · fees {money((position.trading_fee_usd ?? 0) + (position.network_fee_usd ?? 0))}
        </small>)}
      </div>}
      <p className="api-small-note">This action may request current discovery and safety data. UNKNOWN or incomplete evidence blocks trading. This account can record simulated paper trades only; NEXUS does not connect wallets, sign, submit or broadcast transactions.</p>
    </section>
  )
}
