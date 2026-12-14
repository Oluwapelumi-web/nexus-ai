import { useMemo, useState } from 'react'
import ApiResourceNotice from './ApiResourceNotice'
import { filterSortPage, formatUsd } from '../dashboardLogic'

function money(value) {
  return typeof value === 'number' && Number.isFinite(value) ? formatUsd(value) : '—'
}

function StatusBadge({ status }) {
  const label = typeof status === 'string' ? status : 'UNKNOWN'
  return <span className={`api-status-badge api-status-${label.toLowerCase().replaceAll('_', '-')}`}>{label}</span>
}

export function PortfolioPanel({ resource }) {
  const [positionFilter, setPositionFilter] = useState('')
  const [tradeFilter, setTradeFilter] = useState('')
  const [tradePage, setTradePage] = useState(1)
  const portfolio = resource?.data
  const positions = Array.isArray(portfolio?.open_positions) ? portfolio.open_positions : null
  const history = Array.isArray(portfolio?.trade_history) ? portfolio.trade_history : null
  const filteredPositions = positions?.filter((position) => (
    `${position.token_address ?? ''} ${position.status ?? ''}`.toLocaleLowerCase().includes(positionFilter.trim().toLocaleLowerCase())
  ))
  const filteredTrades = history ? [...history].reverse().filter((trade) => (
    `${trade.token_address ?? ''} ${trade.side ?? ''} ${trade.status ?? ''}`.toLocaleLowerCase().includes(tradeFilter.trim().toLocaleLowerCase())
  )) : null
  const tradePageCount = Math.max(1, Math.ceil((filteredTrades?.length ?? 0) / 10))
  const actualTradePage = Math.min(tradePage, tradePageCount)
  const visibleTrades = filteredTrades?.slice((actualTradePage - 1) * 10, actualTradePage * 10)
  return (
    <section className="panel api-data-panel portfolio-api-panel">
      <div className="panel-heading"><h2>Portfolio & Positions</h2><span className="demo-tag">PAPER LEDGER</span></div>
      <ApiResourceNotice resource={resource} />
      {portfolio && (
        <>
          <div className="portfolio-metrics">
            <div><small>Paper cash</small><strong>{money(portfolio.paper_balance_usd)}</strong></div>
            <div>
              <small>Equity</small>
              <strong>{money(portfolio.equity_usd)}</strong>
              {portfolio.equity_status !== 'available' && <span className="metric-caption">Unavailable without fresh position quotes</span>}
            </div>
            <div><small>Starting balance</small><strong>{money(portfolio.starting_balance_usd)}</strong></div>
            <div><small>Configured (.env)</small><strong>{money(portfolio.configured_starting_balance_usd)}</strong></div>
          </div>
          {portfolio.baseline_adjustment_count > 0 && (
            <p className="api-small-note">
              Baseline adjustments: {portfolio.baseline_adjustment_count} ({money(portfolio.net_baseline_adjustment_usd)}, excluded from trading P&amp;L).
            </p>
          )}
          <div className="api-subsection">
            <h3>Open positions <span>{positions?.length ?? portfolio.open_position_count ?? 0}</span></h3>
            {!positions ? <p className="api-empty-text">Position data is unavailable.</p> : positions.length === 0 ? (
              <p className="api-empty-text">No open positions in the current paper ledger.</p>
            ) : (
              <><div className="table-controls"><label>Filter positions <input type="search" value={positionFilter} onChange={(event) => setPositionFilter(event.target.value)} placeholder="Token address or status" /></label><span>{filteredPositions.length} position(s)</span></div>
              {filteredPositions.length === 0 ? <p className="api-empty-text">No positions match this filter.</p> : <div className="api-table-wrap"><table className="api-table">
                <thead><tr><th>Token</th><th>Quantity</th><th>Entry</th><th>Opened</th></tr></thead>
                <tbody>{filteredPositions.map((position) => (
                  <tr key={position.position_id ?? position.token_address}>
                    <td className="address-cell" title={position.token_address}>{position.token_address ?? '—'}</td>
                    <td>{position.quantity ?? '—'}</td>
                    <td>{money(position.entry_price_usd)}</td>
                    <td>{position.opened_at ? new Date(position.opened_at).toLocaleString() : '—'}</td>
                  </tr>
                ))}</tbody>
              </table></div>}</>
            )}
          </div>
          <div className="api-subsection">
            <h3>Recent paper trades</h3>
            {!history ? <p className="api-empty-text">Trade history is unavailable.</p> : history.length === 0 ? (
              <p className="api-empty-text">No paper trades are recorded.</p>
            ) : (
              <><div className="table-controls"><label>Filter trades <input type="search" value={tradeFilter} onChange={(event) => { setTradeFilter(event.target.value); setTradePage(1) }} placeholder="Token, side or status" /></label><span>{filteredTrades.length} trade(s)</span></div>
              {visibleTrades.length === 0 ? <p className="api-empty-text">No trades match this filter.</p> : <div className="api-table-wrap"><table className="api-table">
                <thead><tr><th>Side</th><th>Token</th><th>Fill price</th><th>Filled</th></tr></thead>
                <tbody>{visibleTrades.map((trade) => (
                  <tr key={trade.order_id}>
                    <td>{trade.side ?? '—'}</td>
                    <td className="address-cell" title={trade.token_address}>{trade.token_address ?? '—'}</td>
                    <td>{money(trade.fill_price_usd)}</td>
                    <td>{trade.filled_at ? new Date(trade.filled_at).toLocaleString() : '—'}</td>
                  </tr>
                ))}</tbody>
              </table></div>}
              {filteredTrades.length > 10 && <div className="table-pagination"><span>Page {actualTradePage} of {tradePageCount}</span><button type="button" disabled={actualTradePage <= 1} onClick={() => setTradePage((value) => value - 1)}>Previous</button><button type="button" disabled={actualTradePage >= tradePageCount} onClick={() => setTradePage((value) => value + 1)}>Next</button></div>}</>
            )}
            {portfolio.trade_history_truncated && <small className="api-small-note">Showing the latest 100 of {portfolio.trade_history_count} recorded trades; older history remains in the persisted ledger.</small>}
          </div>
        </>
      )}
    </section>
  )
}

export function PerformancePanel({ resource }) {
  const audit = resource?.data
  const summary = audit?.summary
  return (
    <section className="panel api-data-panel">
      <div className="panel-heading"><h2>Performance</h2><span className="demo-tag">LATEST RETAINED AUDIT</span></div>
      <ApiResourceNotice resource={resource} />
      {audit && (
        <>
          <div className="api-panel-status"><span>Audit</span><StatusBadge status={audit.status} /></div>
          {summary && <div className="performance-metrics">
            <div><small>Starting balance</small><strong>{money(summary.starting_balance_usd)}</strong></div>
            <div><small>Cash balance</small><strong>{money(summary.cash_balance_usd)}</strong></div>
            <div><small>Total equity</small><strong>{money(summary.total_equity_usd)}</strong></div>
            <div><small>Realized P&amp;L</small><strong>{money(summary.realized_pnl_usd)}</strong></div>
            <div><small>Completed trades</small><strong>{summary.completed_trades ?? '—'}</strong></div>
            <div><small>Win rate</small><strong>{Number.isFinite(summary.win_rate_pct) ? `${summary.win_rate_pct}%` : '—'}</strong></div>
            <div><small>Fees</small><strong>{money(summary.total_fees_usd)}</strong></div>
          </div>}
          {summary?.baseline_adjustment_count > 0 && (
            <p className="api-small-note">
              Baseline adjustments: {summary.baseline_adjustment_count} ({money(summary.net_baseline_adjustment_usd)}, excluded from trading P&amp;L).
            </p>
          )}
          {audit.data_integrity && <div className="integrity-state">
            <StatusBadge status={audit.data_integrity.passed ? 'PASS' : 'FAIL'} />
            <span>{audit.data_integrity.passed ? 'Ledger checks passed.' : `${audit.data_integrity.errors?.length ?? 'Some'} ledger issue(s) reported.`}</span>
          </div>}
          <small className="api-small-note">Generated {audit.generated_at ? new Date(audit.generated_at).toLocaleString() : 'time unavailable'}. Only the latest in-memory cycle audit is retained.</small>
        </>
      )}
    </section>
  )
}

export function DiscoveryPanel({ resource, onSelectToken }) {
  const [query, setQuery] = useState('')
  const [sort, setSort] = useState('liquidity')
  const [direction, setDirection] = useState('desc')
  const [page, setPage] = useState(1)
  const count = resource?.payload?.discovered_count
  const records = Array.isArray(resource?.data) ? resource.data : null
  const scope = resource?.payload?.discovery_scope
  const result = useMemo(() => filterSortPage(records, { query, sort, direction, page, pageSize: 8 }), [records, query, sort, direction, page])
  return (
    <section className="panel api-data-panel">
      <div className="panel-heading"><h2>Solana Discovery</h2><span className="demo-tag">DEXSCREENER INDEX</span></div>
      <ApiResourceNotice resource={resource} />
      {Number.isInteger(count) && <p className="discovery-count">Latest cycle reported <strong>{count}</strong> discovered token(s).</p>}
      {scope && <p className="api-small-note">
        Requested {scope.requested_token_count ?? 'unknown'} of {scope.profile_count ?? 'unknown'} profiles in this cycle (limit {scope.request_limit ?? 'unknown'}{scope.truncated ? ' · truncated' : ''}). Coverage includes indexed pools only and is incomplete.
      </p>}
      {records?.length > 0 && <div className="table-controls" aria-label="Discovery filters and sorting">
        <label>Filter tokens <input type="search" value={query} onChange={(event) => { setQuery(event.target.value); setPage(1) }} placeholder="Name, symbol, address, DEX" /></label>
        <label>Sort by <select value={sort} onChange={(event) => setSort(event.target.value)}><option value="liquidity">Liquidity</option><option value="volume">24h volume</option><option value="price">Price</option><option value="token">Token address</option></select></label>
        <button type="button" onClick={() => setDirection((value) => value === 'desc' ? 'asc' : 'desc')} aria-label={`Sort ${direction === 'desc' ? 'ascending' : 'descending'}`} aria-pressed={direction === 'asc'}>{direction === 'desc' ? 'Descending' : 'Ascending'}</button>
      </div>}
      {result.items.map((record) => {
        const pools = record.pool_inventory?.pools ?? []
        const market = record.market_analysis
        const primary = market?.primary_pool
        return (
          <article className="discovery-record" key={record.token_address}>
            <div className="agent-activity-heading">
              <strong className="address-cell" title={record.token_address}>{record.token_address}</strong>
              <StatusBadge status={record.status} />
            </div>
            {onSelectToken && <button type="button" className="token-details-button" onClick={() => onSelectToken(record)}>View token details</button>}
            {primary && <p className="api-small-note">
              Analysis used pool {primary.pair_address ?? 'unknown'} · price {money(primary.price_usd)} · liquidity {money(primary.liquidity_usd)} · 24h volume {money(primary.volume_24h_usd)}.
            </p>}
            {pools.length === 0 ? <p className="api-empty-text">No indexed pool records are available for this token.</p> : (
              <div className="api-table-wrap"><table className="api-table">
                <thead><tr><th>Pool</th><th>DEX hint</th><th>Token side</th><th>Price</th><th>Liquidity</th><th>24h volume</th></tr></thead>
                <tbody>{pools.map((pool, index) => (
                  <tr key={`${pool.pair_address ?? 'pool'}-${index}`}>
                    <td className="address-cell" title={pool.pair_address}>{pool.pair_address ?? '—'}</td>
                    <td>{pool.dex ?? '—'}</td>
                    <td>{pool.token_side ?? '—'}</td>
                    <td>{money(pool.price_usd)}</td>
                    <td>{money(pool.liquidity_usd)}</td>
                    <td>{money(pool.volume_24h_usd)}</td>
                  </tr>
                ))}</tbody>
              </table></div>
            )}
          </article>
        )
      })}
      {result.total > 0 && <div className="table-pagination" aria-label="Discovery pagination">
        <span>{result.total} token(s) · page {result.page} of {result.pageCount}</span>
        <button type="button" disabled={result.page <= 1} onClick={() => setPage((value) => value - 1)}>Previous</button>
        <button type="button" disabled={result.page >= result.pageCount} onClick={() => setPage((value) => value + 1)}>Next</button>
      </div>}
      {records?.length > 0 && result.total === 0 && <p className="api-empty-text">No discovered tokens match this filter.</p>}
      {resource?.error === null && resource?.payload?.reason && resource.payload.status === 'unavailable' && (
        <p className="api-small-note">Discovery data is unavailable for the latest cycle.</p>
      )}
      {records && records.length === 0 && <p className="api-empty-text">The completed discovery request retained no indexed token pool records.</p>}
    </section>
  )
}

export function SafetyPanel({ resource }) {
  const inspections = Array.isArray(resource?.data) ? resource.data : null
  return (
    <section className="panel api-data-panel safety-api-panel">
      <div className="panel-heading"><h2>Token Safety</h2><span className="demo-tag">LATEST CYCLE</span></div>
      <ApiResourceNotice resource={resource} />
      {inspections && (
        <>
          <p className="api-small-note">{resource.payload.scope}</p>
          {inspections.length === 0 ? <p className="api-empty-text">No safety inspections were retained in the latest cycle.</p> : <div className="safety-list">
            {inspections.map((item, index) => {
              const inspection = item.inspection
              const checks = inspection?.checks && typeof inspection.checks === 'object'
                ? Object.entries(inspection.checks)
                : []
              const inventory = inspection?.evidence?.pool_inventory
              return (
                <article className="safety-item" key={`${item.token_address ?? 'token'}-${index}`}>
                  <div className="safety-item-heading">
                    <div><strong className="address-cell" title={item.token_address}>{item.token_address ?? 'Token address unavailable'}</strong>
                      <small>Cycle: {item.cycle_status ?? 'UNKNOWN'}{item.blocked_at ? ` · ${item.blocked_at}` : ''}</small></div>
                    <StatusBadge status={item.status} />
                  </div>
                  {inspection && <div className="safety-checks">
                    {[
                      ['Mint authority revoked', inspection.mint_authority_revoked],
                      ['Freeze authority revoked', inspection.freeze_authority_revoked],
                      ['LP locked or burned', inspection.lp_locked_or_burned],
                      ['Honeypot check passed', inspection.honeypot_check_passed],
                    ].map(([label, value]) => {
                      const status = value === true ? 'PASS' : value === false ? 'FAIL' : 'UNKNOWN'
                      return <div key={label}><span>{label}</span><StatusBadge status={status} /></div>
                    })}
                    {checks.filter(([name]) => name === 'token2022_extensions').map(([name, check]) => (
                      <div key={name}><span>Token-2022 extensions</span><StatusBadge status={check.status} /></div>
                    ))}
                  </div>}
                  {inventory && <div className="coverage-note">
                    <strong>Pool coverage:</strong> {inventory.coverage_complete === true ? 'complete' : 'incomplete'}
                    {inventory.coverage ? ` · ${inventory.coverage.replaceAll('_', ' ')}` : ''}
                    {Number.isInteger(inventory.pool_count) ? ` · ${inventory.pool_count} indexed pool(s)` : ''}
                  </div>}
                  {Array.isArray(inspection?.evidence?.raydium_cpmm_pools) && inspection.evidence.raydium_cpmm_pools.length > 0 && (
                    <div className="coverage-note">Raydium pool identity was resolved; this does not verify LP locking or burning.</div>
                  )}
                  {item.reason && <p className="api-small-note">{item.reason}</p>}
                </article>
              )
            })}
          </div>}
        </>
      )}
    </section>
  )
}
