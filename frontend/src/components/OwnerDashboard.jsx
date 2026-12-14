import { Fragment, useState } from 'react'
import ApiResourceNotice from './ApiResourceNotice'
import { PerformancePanel, PortfolioPanel } from './DashboardApiPanels'
import { normalizeAgentActivity } from '../dashboardLogic'

function timestamp(value) {
  if (!value) return 'Never'
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? 'Unknown' : date.toLocaleString()
}

function statusLabel(value) {
  return typeof value === 'string' ? value.replaceAll('_', ' ') : 'UNKNOWN'
}

export function AgentActivityPanel({ resource, detailed = false }) {
  const agents = normalizeAgentActivity(resource)
  return (
    <section className="panel agent-activity-panel">
      <div className="panel-heading"><h2>Agent activity</h2><span className="demo-tag">{detailed ? 'OWNER DETAIL' : 'PUBLIC SUMMARY'}</span></div>
      {resource && <ApiResourceNotice resource={resource} />}
      {!agents ? <p className="api-empty-text">Agent activity is unavailable.</p> : (
        <div className="agent-activity-list">
          {agents.map((agent) => (
            <article className="agent-activity-item" key={agent.agent}>
              <div className="agent-activity-heading">
                <strong>{statusLabel(agent.agent)}</strong>
                <span className={`api-status-badge api-status-${String(agent.state ?? 'UNKNOWN').toLowerCase()}`}>
                  {agent.state ?? 'UNKNOWN'}
                </span>
              </div>
              <small>Last execution: {timestamp(agent.last_execution_at)}</small>
              {agent.cycle_id && <small>Cycle: {agent.cycle_id}</small>}
              {detailed && agent.reason && <p>{agent.reason}</p>}
            </article>
          ))}
        </div>
      )}
    </section>
  )
}

export default function OwnerDashboard({ owner, view = 'Portfolio' }) {
  const [enrollmentCode, setEnrollmentCode] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const [historyQuery, setHistoryQuery] = useState('')
  const [historyPage, setHistoryPage] = useState(1)
  const session = owner.session
  const privateData = owner.privateData

  async function submitEnrollment(event) {
    event.preventDefault()
    if (!enrollmentCode || submitting) return
    setSubmitting(true)
    const registered = await owner.registerDevice(enrollmentCode.trim())
    if (registered) setEnrollmentCode('')
    setSubmitting(false)
  }

  if (session.status === 'checking') {
    return <section className="panel owner-login-panel" aria-live="polite">Checking owner session…</section>
  }
  if (session.status !== 'authenticated') {
    return (
      <section className="panel owner-login-panel">
        <div className="panel-heading"><h2>Register this owner device</h2><span className="demo-tag">ONE-TIME PAIRING</span></div>
        <p className="api-small-note">To pair this browser, run <code>python -m api.owner_device_cli issue-code</code> in the NEXUS backend terminal, then enter the one-time code shown there. It expires after 10 minutes. The code is not written to application logs.</p>
        {owner.loginError && <p className="api-resource-note api-resource-unavailable" role="alert">{owner.loginError}</p>}
        {session.status === 'unavailable' && <p className="api-resource-note api-resource-unavailable" role="status">Owner device service is unavailable.</p>}
        <form className="owner-login-form" onSubmit={submitEnrollment}>
          <label htmlFor="owner-enrollment-code">One-time pairing code</label>
          <input
            id="owner-enrollment-code"
            type="text"
            autoComplete="one-time-code"
            spellCheck="false"
            value={enrollmentCode}
            onChange={(event) => setEnrollmentCode(event.target.value)}
            required
          />
          <button type="submit" disabled={submitting || session.status === 'unavailable'}>
            {submitting ? 'Registering…' : 'Register this device'}
          </button>
        </form>
      </section>
    )
  }

  const cycle = privateData.cycle
  const progress = cycle?.progress
  const report = cycle?.data
  const paperReport = privateData.paperCycle?.data
  const cycleHistory = Array.isArray(privateData.cycleHistory?.data) ? privateData.cycleHistory.data : null
  const matchingHistory = cycleHistory?.filter((item) => (
    `${item.cycle_id ?? ''} ${item.cycle_type ?? ''} ${item.status ?? ''}`
      .toLocaleLowerCase().includes(historyQuery.trim().toLocaleLowerCase())
  )) ?? null
  const historyPageCount = Math.max(1, Math.ceil((matchingHistory?.length ?? 0) / 10))
  const actualHistoryPage = Math.min(historyPage, historyPageCount)
  const visibleHistory = matchingHistory?.slice((actualHistoryPage - 1) * 10, actualHistoryPage * 10) ?? null
  const paperProgress = privateData.paperCycle?.progress
  const portfolio = privateData.portfolio?.data
  const configuredBalance = portfolio?.configured_starting_balance_usd
  const persistedBalance = portfolio?.starting_balance_usd
  const baselineDelta = Number.isFinite(configuredBalance) && Number.isFinite(persistedBalance)
    ? configuredBalance - persistedBalance : 0
  const paperCycleRunning = ['RUNNING', 'QUEUED'].includes(paperProgress?.status)
  const cycleRunning = progress?.status === 'RUNNING' || progress?.status === 'QUEUED'
  const portfolioResource = privateData.portfolio
    ? { ...privateData.portfolio, payload: privateData.portfolio, status: privateData.portfolio.status }
    : null
  const performanceResource = privateData.performance
    ? { ...privateData.performance, payload: privateData.performance, status: privateData.performance.status }
    : null

  return (
    <div className="owner-dashboard-content">
      <section className="panel owner-controls-panel">
        <div className="panel-heading">
          <div><h2>Private owner dashboard</h2><small>Registered device · expires {timestamp(session.expiresAt)}</small></div>
          <button type="button" className="owner-logout-button" onClick={owner.signOut}>Revoke this device</button>
        </div>
        {owner.loginError && <p className="api-resource-note api-resource-unavailable" role="alert">{owner.loginError}</p>}
        {privateData.error && <p className="api-resource-note api-resource-stale" role="status">{privateData.error}</p>}
        <div className="owner-cycle-action">
          <div>
            <strong>Solana intelligence cycle</strong>
            <small>Read-only discovery, market analysis and safety evidence. No strategy execution or trades.</small>
          </div>
          <button type="button" onClick={owner.runCycle} disabled={cycleRunning || paperCycleRunning || owner.cycleSubmitting || owner.paperCycleSubmitting}>
            {progress?.status === 'QUEUED' ? 'Cycle queued…' : progress?.status === 'RUNNING' ? 'Cycle running…' : owner.cycleSubmitting ? 'Starting…' : 'Start intelligence cycle'}
          </button>
        </div>
        {view === 'Portfolio' && <div className="owner-cycle-action">
          <div>
            <strong>Paper-trading validation cycle</strong>
            <small>Explicit owner request · paper ledger only. UNKNOWN safety, a missing current risk snapshot, or a missing independent execution quote blocks orders. No live transaction path is available.</small>
          </div>
          <button type="button" onClick={owner.runPaperCycle} disabled={paperCycleRunning || cycleRunning || owner.paperCycleSubmitting || owner.cycleSubmitting}>
            {paperProgress?.status === 'QUEUED' ? 'Paper cycle queued…' : paperCycleRunning ? 'Paper cycle running…' : owner.paperCycleSubmitting ? 'Starting…' : 'Run paper validation cycle'}
          </button>
        </div>}
        {view === 'Portfolio' && Math.abs(baselineDelta) > 0.000001 && <div className="owner-cycle-action">
          <div>
            <strong>Paper account baseline differs from configuration</strong>
            <small>Configured {configuredBalance} USD · persisted {persistedBalance} USD. Applying the configured baseline changes paper cash by {baselineDelta.toFixed(2)} USD and is excluded from trading P&amp;L.</small>
          </div>
          <button
            type="button"
            disabled={owner.baselineAdjustmentSubmitting}
            onClick={() => {
              const confirmed = globalThis.confirm(
                `Apply configured paper starting balance? Paper cash will change by ${baselineDelta.toFixed(2)} USD. This is an audited baseline adjustment, not trading P&L.`,
              )
              if (confirmed) owner.adjustConfiguredBaseline()
            }}
          >
            {owner.baselineAdjustmentSubmitting ? 'Applying…' : 'Apply configured balance'}
          </button>
        </div>}
        {view === 'Portfolio' && <div className="cycle-progress" aria-live="polite">
          <span className={`api-status-badge api-status-${String(paperProgress?.status ?? 'NOT_YET_RUN').toLowerCase().replaceAll('_', '-')}`}>
            Paper cycle: {paperProgress?.status ?? 'NOT YET RUN'}
          </span>
          {paperProgress?.cycle_id && <small>Cycle {paperProgress.cycle_id}</small>}
          {paperProgress?.reason && <span>{paperProgress.reason}</span>}
        </div>}
        <div className="cycle-progress" aria-live="polite">
          <span className={`api-status-badge api-status-${String(progress?.status ?? 'NOT_YET_RUN').toLowerCase().replaceAll('_', '-')}`}>
            {progress?.status ?? 'NOT YET RUN'}
          </span>
          <span>{progress?.stage ? `Stage: ${statusLabel(progress.stage)}` : 'No cycle is active.'}</span>
          {progress?.processed_count !== undefined && <span>{progress.processed_count} / {progress.total_candidates ?? 0} tokens processed</span>}
          {progress?.cycle_id && <small>Cycle {progress.cycle_id}</small>}
        </div>
        {report && <p className="api-small-note">
          Latest report: {report.discovered_count} discovery records, {report.candidate_count} unique tokens, {report.analysed_count} analyses, {report.safety_inspected_count} safety inspections, {report.blocked_count} blocked. Indexed DexScreener pools are incomplete coverage.
        </p>}
      </section>

      <div className="owner-private-grid">
        {view === 'Portfolio' && privateData.portfolio && <PortfolioPanel resource={portfolioResource} />}
        {view === 'Audit' && privateData.performance && <PerformancePanel resource={performanceResource} />}
        {view === 'Audit' && <AgentActivityPanel resource={privateData.agents} detailed />}
      </div>

      {view === 'Portfolio' && report?.results && (
        <section className="panel owner-cycle-results">
          <div className="panel-heading"><h2>Latest cycle results</h2><span className="demo-tag">{report.cycle_type === 'paper_trading' ? 'PAPER TRADING' : 'INTELLIGENCE ONLY'}</span></div>
          {report.errors?.map((error, index) => <p className="api-resource-note api-resource-unavailable" key={`${error.stage}-${index}`}>{error.error}</p>)}
          <div className="api-table-wrap"><table className="api-table">
            <thead><tr><th>Token</th><th>Result</th><th>Market</th><th>Strategy</th><th>Safety</th><th>Risk</th><th>Paper execution</th><th>Reason</th></tr></thead>
            <tbody>{report.results.map((item, index) => {
              const discovery = item.discovery_record
              const pools = discovery?.pool_inventory?.pools ?? []
              const inspection = item.stages?.token_safety
              const checks = inspection?.checks && typeof inspection.checks === 'object'
                ? Object.entries(inspection.checks) : []
              const evidence = inspection?.evidence ?? {}
              return <Fragment key={`${item.token_address ?? 'unknown'}-${index}`}>
                <tr key={`${item.token_address ?? 'unknown'}-${index}`}>
                  <td className="address-cell" title={item.token_address}>{item.token_address ?? 'Malformed record'}</td>
                  <td>{item.status ?? 'UNKNOWN'}</td>
                  <td>{item.stages?.market_analysis?.status ?? 'NOT RUN'}{item.stages?.market_analysis?.primary_pool?.pair_address ? ` · ${item.stages.market_analysis.primary_pool.pair_address}` : ''}</td>
                  <td>{item.stages?.strategy?.signal ?? 'NOT RUN'}{Number.isFinite(item.stages?.strategy?.score) ? ` · ${item.stages.strategy.score}` : ''}</td>
                  <td>{inspection?.status ?? 'NOT RUN'}</td>
                  <td>{item.stages?.risk?.decision ?? item.stages?.risk?.status ?? 'NOT RUN'}{Array.isArray(item.stages?.risk?.reasons) && item.stages.risk.reasons.length ? ` · ${item.stages.risk.reasons.join(', ')}` : ''}</td>
                  <td>{item.stages?.execution?.status ?? (item.status === 'PAPER_EXECUTED' ? 'PAPER_EXECUTED' : 'NOT EXECUTED')}</td>
                  <td>{item.reason ?? item.stages?.market_analysis?.reason ?? inspection?.reason ?? '—'}</td>
                </tr>
                <tr key={`${item.token_address ?? 'unknown'}-${index}-evidence`}>
                  <td colSpan="8"><details className="cycle-evidence-details">
                    <summary>Pool metrics and safety evidence · {pools.length} indexed pool(s)</summary>
                    {discovery?.pool_inventory && <p className="api-small-note">Coverage: {discovery.pool_inventory.coverage ?? 'unknown'} · complete: {discovery.pool_inventory.coverage_complete === true ? 'yes' : 'no'}</p>}
                    {pools.map((pool, poolIndex) => <div className="cycle-pool-evidence" key={`${pool.pair_address ?? 'pool'}-${poolIndex}`}>
                      <strong>Pool {pool.pair_address ?? 'unknown'} · {pool.dex ?? 'DEX unknown'} · token side {pool.token_side ?? 'unknown'}</strong>
                      <span>Price {pool.price_usd ?? 'unavailable'} USD · liquidity {pool.liquidity_usd ?? 'unavailable'} USD · 24h volume {pool.volume_24h_usd ?? 'unavailable'} USD</span>
                      <small>Received {timestamp(pool.received_at)} · provider observation {timestamp(pool.source_observed_at)}</small>
                    </div>)}
                    {checks.length > 0 && <div className="cycle-safety-evidence"><strong>Individual safety checks</strong>
                      {checks.map(([name, check]) => <div key={name}><span>{statusLabel(name)}</span><strong>{check?.status ?? 'UNKNOWN'}</strong><small>{check?.reason ?? 'No reason retained.'}{check?.source ? ` · ${check.source}` : ''}</small></div>)}
                    </div>}
                    <p className="api-small-note">Evidence sources: Solana RPC {evidence.solana_rpc?.provider ?? 'unavailable'} · RugCheck {evidence.rugcheck?.provider ?? 'unavailable'} · LP verification remains independent and must not be inferred from indexed pool data.</p>
                  </details></td>
                </tr>
              </Fragment>
            })}</tbody>
          </table></div>
        </section>
      )}
      {view === 'Audit' && paperReport?.results && (
        <section className="panel owner-cycle-results">
          <div className="panel-heading"><h2>Latest paper-trading cycle</h2><span className="demo-tag">PAPER ONLY · LIVE DISABLED</span></div>
          <p className="api-small-note">
            Cycle {paperReport.cycle_id ?? 'unavailable'} · {timestamp(paperReport.started_at)} – {timestamp(paperReport.finished_at)} · {paperReport.executed_count ?? 0} paper execution(s) · {paperReport.blocked_count ?? 0} blocked.
          </p>
          <div className="api-table-wrap"><table className="api-table">
            <thead><tr><th>Token</th><th>Strategy</th><th>Safety</th><th>Risk decision</th><th>Execution</th><th>Decision reason</th><th>Evidence</th></tr></thead>
            <tbody>{paperReport.results.map((item, index) => {
              const safety = item.stages?.token_safety
              const checks = safety?.checks && typeof safety.checks === 'object'
                ? Object.entries(safety.checks) : []
              const providers = safety?.provider_availability ?? {}
              const inventory = item.discovery_record?.pool_inventory
              const pools = inventory?.pools ?? []
              return <tr key={`${item.token_address ?? 'unknown'}-${index}`}>
                <td className="address-cell" title={item.token_address}>{item.token_address ?? 'Malformed record'}</td>
                <td>{item.stages?.strategy?.signal ?? 'NOT RUN'}{Number.isFinite(item.stages?.strategy?.score) ? ` · ${item.stages.strategy.score}` : ''}</td>
                <td>{safety?.status ?? 'NOT RUN'}</td>
                <td>{item.stages?.risk?.decision ?? 'NOT RUN'}</td>
                <td>{item.status === 'PAPER_EXECUTED' ? 'PAPER_EXECUTED' : 'NOT EXECUTED'}</td>
                <td>{item.reason ?? item.stages?.risk?.reasons?.join(', ') ?? safety?.reason ?? '—'}</td>
                <td><details className="cycle-evidence-details"><summary>View</summary>
                  <p>Indexed coverage: {inventory?.coverage ?? 'unavailable'} · complete: {inventory?.coverage_complete === true ? 'yes' : 'no'}</p>
                  {pools.map((pool, poolIndex) => <div className="cycle-pool-evidence" key={`${pool.pair_address ?? 'pool'}-${poolIndex}`}>
                    <strong>{pool.pair_address ?? 'Unknown pool'} · {pool.dex ?? 'DEX unknown'}</strong>
                    <span>Price {pool.price_usd ?? 'unavailable'} USD · liquidity {pool.liquidity_usd ?? 'unavailable'} USD · 24h volume {pool.volume_24h_usd ?? 'unavailable'} USD</span>
                    <small>Received {timestamp(pool.received_at)} · provider observation {timestamp(pool.source_observed_at)}</small>
                  </div>)}
                  {checks.map(([name, check]) => <div className="cycle-check-line" key={name}><strong>{statusLabel(name)} · {check?.status ?? 'UNKNOWN'}</strong><small>{check?.reason ?? 'No reason retained.'} · {check?.source ?? 'Source unavailable'}</small></div>)}
                  {item.stages?.execution && <p className="api-small-note">Paper order {item.stages.execution.order_id ?? 'ID unavailable'} · position {item.stages.execution.position_id ?? 'not recorded'} · originating cycle {item.stages.execution.originating_cycle_id ?? item.stages.execution.cycle_id ?? 'not linked'}</p>}
                  <p className="api-small-note">RPC retrieval: {providers.solana_rpc?.retrieval ?? 'not retained'} · RugCheck retrieval: {providers.rugcheck?.retrieval ?? 'not retained'} · Honeypot: {providers.honeypot?.status ?? 'UNKNOWN'} from {providers.honeypot?.provider ?? 'unconfigured'}</p>
                </details></td>
              </tr>
            })}</tbody>
          </table></div>
          {paperReport.results.length === 0 && <p className="api-empty-text">The retained paper cycle contains no token decisions.</p>}
        </section>
      )}
      {view === 'Audit' && <section className="panel owner-cycle-results">
        <div className="panel-heading"><h2>Cycle history</h2><span className="demo-tag">PERSISTED · LATEST 100</span></div>
        {!cycleHistory ? <p className="api-empty-text">Cycle history is unavailable.</p> : cycleHistory.length === 0 ? (
          <p className="api-empty-text">No intelligence or paper-trading cycles are recorded.</p>
        ) : <>
        <div className="table-controls"><label>Filter cycle history <input type="search" value={historyQuery} onChange={(event) => { setHistoryQuery(event.target.value); setHistoryPage(1) }} placeholder="Cycle ID, type or status" /></label><span>{matchingHistory.length} cycle(s)</span></div>
        {visibleHistory.length === 0 ? <p className="api-empty-text">No cycles match this filter.</p> : <div className="api-table-wrap"><table className="api-table">
          <thead><tr><th>Cycle</th><th>Type</th><th>Status</th><th>Discovered</th><th>Paper executions</th><th>Blocked</th><th>Finished</th><th>Export</th></tr></thead>
          <tbody>{visibleHistory.map((item) => (
            <tr key={item.cycle_id}>
              <td className="address-cell" title={item.cycle_id}>{item.cycle_id}</td>
              <td>{item.cycle_type === 'paper_trading' ? 'Paper trading' : 'Intelligence only'}</td>
              <td>{item.status ?? 'UNKNOWN'}</td>
              <td>{item.discovered_count ?? '—'}</td>
              <td>{item.executed_count ?? 0}</td>
              <td>{item.blocked_count ?? '—'}</td>
              <td>{timestamp(item.finished_at)}</td>
              <td><a className="report-export-link" href={`/api/owner/cycle-reports/${encodeURIComponent(item.cycle_id)}/export`}>JSON</a></td>
            </tr>
          ))}</tbody>
        </table></div>}
        {matchingHistory.length > 10 && <div className="table-pagination"><span>Page {actualHistoryPage} of {historyPageCount}</span><button type="button" disabled={actualHistoryPage <= 1} onClick={() => setHistoryPage((value) => value - 1)}>Previous</button><button type="button" disabled={actualHistoryPage >= historyPageCount} onClick={() => setHistoryPage((value) => value + 1)}>Next</button></div>}
        </>}
      </section>}
    </div>
  )
}
