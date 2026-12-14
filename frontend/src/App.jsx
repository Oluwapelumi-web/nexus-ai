import { useEffect, useMemo, useState } from 'react'
import {
  Activity, Bell, Check, ChevronDown, Command, LayoutDashboard,
  RefreshCw, Search, Send, Settings2, ShieldCheck, Wallet, X,
  UserRound,
} from 'lucide-react'
import useMarketStream from './hooks/useMarketStream'
import useDashboardApi from './hooks/useDashboardApi'
import useOwnerDashboard from './hooks/useOwnerDashboard'
import MarketChart from './components/MarketChart'
import ApiResourceNotice from './components/ApiResourceNotice'
import { DiscoveryPanel, SafetyPanel } from './components/DashboardApiPanels'
import OwnerDashboard, { AgentActivityPanel } from './components/OwnerDashboard'
import CustomerAccount from './components/CustomerAccount'
import { CHART_INTERVALS, getCandleHistory } from './api/marketApi'
import {
  calculateRiskPreview,
  DASHBOARD_SEARCH_ITEMS,
  formatUsd,
  getMarketEventTime,
  getQuoteFreshness,
  MARKET_DEFINITIONS,
  mergeCandleSnapshots,
  mergeLiveCandles,
  mergeTickerSnapshots,
  searchDashboardItems,
} from './dashboardLogic'
import './App.css'

const marketSearchItems = MARKET_DEFINITIONS.map((market) => ({
  ...market,
  category: 'Market',
}))
const searchableItems = [...marketSearchItems, ...DASHBOARD_SEARCH_ITEMS]

const connectionLabels = {
  connecting: 'FEED CONNECTING',
  connected: 'FEED CONNECTED · WAITING FOR DATA',
  live: 'MARKET FEED LIVE',
  disconnected: 'FEED DISCONNECTED',
}

function readCompactPreference() {
  try {
    return window.localStorage.getItem('nexus.compactMarketStrip') === 'true'
  } catch {
    return false
  }
}

function eventTimeLabel(value) {
  if (!Number.isFinite(value)) return 'No market event received yet.'
  return `Last market event: ${new Date(value).toLocaleString()}`
}

function App() {
  const [activePage, setActivePage] = useState('Overview')
  const [selectedMarket, setSelectedMarket] = useState('BTCUSDT')
  const [activePopover, setActivePopover] = useState(null)
  const [searchQuery, setSearchQuery] = useState('')
  const [orderType, setOrderType] = useState('Market')
  const [chartInterval, setChartInterval] = useState('1m')
  const [historyData, setHistoryData] = useState({ key: null, candles: [] })
  const [historyState, setHistoryState] = useState({ key: null, error: null })
  const [amountInput, setAmountInput] = useState('')
  const [riskInput, setRiskInput] = useState('')
  const [compactMarketStrip, setCompactMarketStrip] = useState(readCompactPreference)
  const {
    marketData: websocketMarketData,
    candlesBySymbol: websocketCandles,
    lastEventTime,
    connectionStatus,
  } = useMarketStream()
  const { resources, refreshAll } = useDashboardApi()
  const owner = useOwnerDashboard()
  const cachedMarket = resources.market.data
  const marketData = useMemo(
    () => mergeTickerSnapshots(cachedMarket?.tickers, websocketMarketData),
    [cachedMarket?.tickers, websocketMarketData],
  )
  const candlesBySymbol = useMemo(
    () => mergeCandleSnapshots(cachedMarket?.latest_candles, websocketCandles),
    [cachedMarket?.latest_candles, websocketCandles],
  )
  const backendStatus = resources.status.data
  const apiRefreshing = Object.values(resources).some((resource) => resource.refreshing)

  const selectedMarketDefinition = MARKET_DEFINITIONS.find(
    (market) => market.key === selectedMarket,
  ) ?? MARKET_DEFINITIONS[0]
  const selectedTicker = marketData[selectedMarketDefinition.key]
  const selectedCandles = candlesBySymbol[selectedMarketDefinition.key] ?? []
  const chartRequestKey = `${selectedMarketDefinition.key}:${chartInterval}`
  const chartHistoryLoading = historyState.key !== chartRequestKey
  const chartHistoryError = historyState.key === chartRequestKey ? historyState.error : null
  const currentHistoryCandles = historyData.key === chartRequestKey ? historyData.candles : []
  const chartCandles = chartInterval === '1m'
    ? mergeLiveCandles(currentHistoryCandles, selectedCandles)
    : currentHistoryCandles
  const selectedTickerFreshness = getQuoteFreshness(selectedTicker)
  const preview = calculateRiskPreview(amountInput, riskInput)
  const searchResults = useMemo(
    () => searchDashboardItems(searchQuery, searchableItems),
    [searchQuery],
  )

  useEffect(() => {
    try {
      window.localStorage.setItem('nexus.compactMarketStrip', String(compactMarketStrip))
    } catch {
      // Display preference remains usable for this session if storage is unavailable.
    }
  }, [compactMarketStrip])

  useEffect(() => {
    if (!activePopover) return undefined
    function handleEscape(event) {
      if (event.key === 'Escape') setActivePopover(null)
    }
    window.addEventListener('keydown', handleEscape)
    return () => window.removeEventListener('keydown', handleEscape)
  }, [activePopover])

  useEffect(() => {
    const controller = new AbortController()
    let active = true
    const timeout = setTimeout(() => controller.abort(), 10_000)
    getCandleHistory(selectedMarketDefinition.key, chartInterval, { signal: controller.signal })
      .then((candles) => {
        if (!active) return
        setHistoryData({ key: chartRequestKey, candles })
        setHistoryState({ key: chartRequestKey, error: null })
      })
      .catch((error) => {
        if (!active) return
        if (error?.name === 'AbortError' && controller.signal.aborted) {
          setHistoryState({ key: chartRequestKey, error: 'Candle history request timed out.' })
        } else {
          setHistoryState({ key: chartRequestKey, error: error.message || 'Candle history is unavailable.' })
        }
      })
      .finally(() => clearTimeout(timeout))
    return () => {
      active = false
      clearTimeout(timeout)
      controller.abort()
    }
  }, [selectedMarketDefinition.key, chartInterval, chartRequestKey])

  function togglePopover(name) {
    setActivePopover((current) => current === name ? null : name)
  }

  function chooseSearchResult(item) {
    if (item.category === 'Market') {
      setSelectedMarket(item.key)
    } else if (item.page) {
      setActivePage(item.page)
    }
    setSearchQuery('')
    setActivePopover(null)
  }

  const changeValue = selectedTicker ? Number(selectedTicker.price_change_percent) : null
  const selectedPrice = selectedTicker && Number.isFinite(Number(selectedTicker.price))
    ? formatUsd(Number(selectedTicker.price))
    : '—'
  const backendState = !resources.status.payload
    ? resources.status.status === 'unavailable' ? 'unavailable' : 'loading'
    : resources.status.stale ? 'stale'
      : backendStatus?.backend === 'available' ? 'available' : 'unavailable'
  const backendStreamConnected = backendStatus?.binance_stream?.connected
  const backendLabel = backendState === 'loading' ? 'BACKEND CHECKING'
    : backendState === 'unavailable' ? 'BACKEND UNAVAILABLE'
      : backendState === 'stale' ? 'BACKEND STATUS STALE'
        : backendStreamConnected ? 'API ONLINE · FEED CONNECTED' : 'API ONLINE · FEED DISCONNECTED'
  const liveExecution = backendStatus?.live_execution_enabled
  const modeLabel = typeof backendStatus?.trading_mode === 'string'
    ? `${backendStatus.trading_mode.toUpperCase()} MODE`
    : 'MODE UNAVAILABLE'
  const executionLabel = liveExecution === false ? 'LIVE EXECUTION DISABLED'
    : liveExecution === true ? 'LIVE EXECUTION ENABLED'
      : 'LIVE EXECUTION STATUS UNKNOWN'

  return (
    <main className={`nexus${compactMarketStrip ? ' compact-market-strip' : ''}`}>
      <header className="topbar">
        <div className="brand">
          <div className="brand-mark"><Command size={21} /></div>
          <div>
            <div className="brand-name">NEXUS<span>AI</span></div>
            <div className="brand-sub">INTELLIGENCE TERMINAL</div>
          </div>
        </div>

        <nav className="main-nav" aria-label="Main navigation">
          {[
            { label: 'Overview', Icon: LayoutDashboard },
            { label: 'Markets', Icon: Activity },
            { label: 'Intelligence', Icon: Bell },
            { label: 'Portfolio', Icon: Wallet },
            { label: 'Audit', Icon: ShieldCheck },
            { label: 'Customer Account', Icon: UserRound },
          ].map(({ label, Icon }) => (
            <button
              className={`nav-item ${activePage === label ? 'active' : ''}`}
              key={label}
              type="button"
              aria-current={activePage === label ? 'page' : undefined}
              onClick={() => setActivePage(label)}
            >
              <Icon size={16} /> {label}
            </button>
          ))}
        </nav>

        <div className="top-actions">
          <div className={`system-status stream-${backendState}`} title={`Dashboard WebSocket: ${connectionLabels[connectionStatus] ?? 'unknown'}`}>
            <span /> {backendLabel}
          </div>
          <div className="paper-badge"><ShieldCheck size={14} /> {modeLabel}</div>
          <button
            className="icon-button api-refresh-button"
            type="button"
            aria-label="Refresh dashboard data"
            title="Refresh read-only dashboard data"
            disabled={apiRefreshing}
            onClick={() => refreshAll()}
          >
            <RefreshCw size={16} className={apiRefreshing ? 'refresh-spinning' : ''} />
          </button>
          <button
            className="icon-button"
            type="button"
            aria-label="Search dashboard"
            aria-expanded={activePopover === 'search'}
            onClick={() => togglePopover('search')}
          >
            <Search size={18} />
          </button>
          <button
            className="icon-button notification-trigger"
            type="button"
            aria-label="Notifications"
            aria-expanded={activePopover === 'notifications'}
            onClick={() => togglePopover('notifications')}
          >
            <Bell size={18} />
          </button>
          <button
            className="profile-button"
            type="button"
            aria-label="Settings"
            aria-expanded={activePopover === 'settings'}
            onClick={() => togglePopover('settings')}
          >
            <Settings2 size={17} /><ChevronDown size={14} />
          </button>
        </div>
      </header>

      <section className="ticker" aria-label="Live market watch">
        <div className="ticker-label"><Activity size={14} /> MARKET WATCH</div>
        {MARKET_DEFINITIONS.map((market) => {
          const live = marketData[market.key]
          const freshness = getQuoteFreshness(live)
          const numericChange = live ? Number(live.price_change_percent) : null
          const validChange = Number.isFinite(numericChange) ? numericChange : null
          const price = live && Number.isFinite(Number(live.price))
            ? formatUsd(Number(live.price))
            : '—'
          const change = freshness === 'unavailable'
            ? 'UNAVAILABLE'
            : freshness === 'stale'
              ? 'STALE QUOTE'
              : freshness === 'timestamp_unknown'
                ? 'TIME UNKNOWN'
                : validChange === null ? 'UNAVAILABLE'
            : `${validChange > 0 ? '+' : ''}${validChange.toFixed(2)}%`
          return (
            <button
              className={`ticker-item${selectedMarket === market.key ? ' ticker-item-selected' : ''}`}
              key={market.key}
              type="button"
              onClick={() => setSelectedMarket(market.key)}
              aria-pressed={selectedMarket === market.key}
            >
              <span>{market.symbol}</span>
              <strong>{price}</strong>
              <span className={freshness === 'stale' || freshness === 'timestamp_unknown' ? 'market-stale-label' : freshness === 'unavailable' || validChange === null ? '' : validChange >= 0 ? 'positive' : 'negative'}>
                {change}
              </span>
            </button>
          )
        })}
        <div className={`demo-label ${resources.market.stale ? 'market-stale-label' : ''}`}>
          {resources.market.stale ? 'API SNAPSHOT STALE'
            : resources.market.status === 'unavailable' ? 'API SNAPSHOT UNAVAILABLE'
              : connectionStatus === 'live' ? 'LIVE BINANCE DATA'
                : connectionLabels[connectionStatus] ?? 'FEED STATUS UNKNOWN'}
        </div>
      </section>

      <section className="page-heading">
        <div>
          <div className="eyebrow">NEXUS / {activePage.toUpperCase()}</div>
          <h1>{activePage}</h1>
          <p>{activePage === 'Portfolio' ? 'Authenticated paper ledger and open positions.' : activePage === 'Audit' ? 'Retained paper-cycle decisions and performance audit.' : activePage === 'Intelligence' ? 'Discovery records, market analysis and token-safety evidence.' : activePage === 'Markets' ? 'Cached market feed and indexed Solana pool observations.' : 'System status and current market context.'}</p>
        </div>
        <div className="heading-actions">
          <span className={`mode-label ${liveExecution === true ? 'execution-enabled' : ''}`}><ShieldCheck size={15} /> {executionLabel}</span>
          <div className="workspace-select-wrap">
            <button
              className="workspace-button"
              type="button"
              aria-expanded={activePopover === 'workspace'}
              onClick={() => togglePopover('workspace')}
            >
              Main Workspace <ChevronDown size={15} />
            </button>
            {activePopover === 'workspace' && (
              <div className="workspace-menu" role="menu" aria-label="Workspace">
                <div className="popover-heading"><strong>Workspace</strong><button type="button" aria-label="Close workspace menu" onClick={() => setActivePopover(null)}><X size={15} /></button></div>
                <button className="workspace-option" type="button" role="menuitemradio" aria-checked="true" onClick={() => setActivePopover(null)}>
                  <span><Check size={15} /> Main Workspace</span><small>Active</small>
                </button>
                <p className="popover-note">No other workspaces are configured.</p>
              </div>
            )}
          </div>
        </div>
      </section>

      <section className={`workspace ${activePage.toLowerCase()}-workspace`} hidden={!['Overview', 'Markets'].includes(activePage)}>
        <aside className="panel order-panel" hidden={activePage !== 'Overview'}>
          <div className="panel-heading"><h2>Order Entry</h2><span className="local-only-label">LOCAL PREVIEW</span></div>

          <div className="asset-selector-wrap">
            <button
              className="asset-selector"
              type="button"
              aria-expanded={activePopover === 'market'}
              onClick={() => togglePopover('market')}
            >
              <span className={`asset-icon asset-${selectedMarketDefinition.key}`}>
                {selectedMarketDefinition.icon}
              </span>
              <span className="asset-name">
                <strong>{selectedMarketDefinition.symbol.replace('/', ' / ')}</strong>
                <small>{selectedMarketDefinition.name}</small>
              </span>
              <ChevronDown size={16} />
            </button>
            {activePopover === 'market' && (
              <div className="market-menu" role="listbox" aria-label="Select market pair">
                {MARKET_DEFINITIONS.map((market) => {
                  const ticker = marketData[market.key]
                  const price = ticker && Number.isFinite(Number(ticker.price))
                    ? formatUsd(Number(ticker.price))
                    : 'No live quote yet'
                  return (
                    <button
                      className="market-option"
                      type="button"
                      role="option"
                      aria-selected={selectedMarket === market.key}
                      key={market.key}
                      onClick={() => {
                        setSelectedMarket(market.key)
                        setActivePopover(null)
                      }}
                    >
                      <span className={`asset-icon asset-${market.key}`}>{market.icon}</span>
                      <span><strong>{market.symbol}</strong><small>{market.name}</small></span>
                      <span className="market-option-price">{price}</span>
                    </button>
                  )
                })}
              </div>
            )}
          </div>

          <div className="demo-notice">PAPER MODE · ORDER SUBMISSION DISABLED</div>
          <div className="field-label">ORDER TYPE</div>
          <div className="order-types" role="group" aria-label="Order type">
            {['Market', 'Limit'].map((type) => (
              <button
                type="button"
                className={orderType === type ? 'selected' : ''}
                aria-pressed={orderType === type}
                key={type}
                onClick={() => setOrderType(type)}
              >
                {type}
              </button>
            ))}
          </div>
          <p className="order-type-note">Selection only. This does not submit an order.</p>

          <label className="field-label" htmlFor="order-amount">AMOUNT (USD)</label>
          <div className={`numeric-field${preview.errors.amount ? ' has-error' : ''}`}>
            <span>$</span>
            <input
              id="order-amount"
              type="number"
              min="0"
              step="any"
              inputMode="decimal"
              placeholder="Enter amount"
              value={amountInput}
              aria-invalid={Boolean(preview.errors.amount)}
              aria-describedby={preview.errors.amount ? 'amount-error' : undefined}
              onChange={(event) => setAmountInput(event.target.value)}
            />
          </div>
          {preview.errors.amount && <small className="field-error" id="amount-error" role="alert">{preview.errors.amount}</small>}

          <label className="field-label" htmlFor="risk-percent">RISK PERCENTAGE</label>
          <div className={`numeric-field${preview.errors.risk ? ' has-error' : ''}`}>
            <input
              id="risk-percent"
              type="number"
              min="0"
              max="100"
              step="any"
              inputMode="decimal"
              placeholder="Enter percentage"
              value={riskInput}
              aria-invalid={Boolean(preview.errors.risk)}
              aria-describedby={preview.errors.risk ? 'risk-error' : undefined}
              onChange={(event) => setRiskInput(event.target.value)}
            />
            <span>%</span>
          </div>
          {preview.errors.risk && <small className="field-error" id="risk-error" role="alert">{preview.errors.risk}</small>}

          <div className="risk-preview" aria-live="polite">
            <div><ShieldCheck size={15} /><strong>LOCAL RISK PREVIEW</strong></div>
            <span className="risk-estimate">
              {preview.riskAmount === null ? 'Enter valid inputs' : formatUsd(preview.riskAmount)}
            </span>
            <small>Estimate from the entered amount and percentage only. Not an approved trade or actual portfolio risk.</small>
          </div>

          <div className="order-actions">
            <button className="buy-button" type="button" disabled>Buy — Paper</button>
            <button className="sell-button" type="button" disabled>Sell — Paper</button>
          </div>
          <small className="disabled-note">Order submission is not available in this dashboard.</small>
        </aside>

        <section className="panel chart-panel">
          <div className="panel-heading">
            <div><h2>{selectedMarketDefinition.symbol.replace('/', ' / ')}</h2><small>{selectedMarketDefinition.name} · Market overview</small></div>
            <div className="chart-price">
              <strong>{selectedPrice}</strong>
              <span className={changeValue === null ? '' : changeValue >= 0 ? 'positive' : 'negative'}>
                {selectedTicker && Number.isFinite(changeValue)
                  ? `${changeValue > 0 ? '+' : ''}${changeValue.toFixed(2)}%`
                  : 'WAITING FOR DATA'}
              </span>
            </div>
          </div>
          <div className="chart-toolbar" aria-label="Chart interval">
            <div className="chart-intervals" role="group" aria-label="Chart interval">
              {CHART_INTERVALS.map((interval) => <button
                type="button" key={interval} className={chartInterval === interval ? 'selected' : ''}
                aria-pressed={chartInterval === interval} onClick={() => setChartInterval(interval)}
              >{interval}</button>)}
            </div>
            <span className="chart-demo">
              {chartHistoryLoading ? `LOADING ${chartInterval.toUpperCase()} HISTORY`
                : chartHistoryError ? `${chartInterval.toUpperCase()} HISTORY UNAVAILABLE`
                  : chartInterval === '1m' && selectedCandles.length ? 'LIVE 1M CANDLES'
                    : `${chartCandles.length} ${chartInterval.toUpperCase()} CANDLES`}
            </span>
          </div>
          {chartHistoryError && <p className="api-resource-note api-resource-unavailable" role="status">{chartHistoryError}</p>}
          <div className="market-api-context">
            <ApiResourceNotice resource={resources.market} />
            <small>
              Quote {selectedTickerFreshness === 'fresh' ? 'fresh' : selectedTickerFreshness === 'stale' ? 'stale' : selectedTickerFreshness === 'timestamp_unknown' ? 'timestamp unknown' : 'unavailable'}
              {selectedTicker ? ` · ${websocketMarketData[selectedMarketDefinition.key] === selectedTicker ? 'WebSocket' : 'API cache'}` : ''}
              {getMarketEventTime(selectedTicker) !== null ? ` · event ${new Date(getMarketEventTime(selectedTicker)).toLocaleString()}` : ''}
              {Number.isFinite(resources.market.updatedAt) ? ` · API checked ${new Date(resources.market.updatedAt).toLocaleTimeString()}` : ''}
            </small>
          </div>
          <div className="chart-container">
            <MarketChart candles={chartCandles} />
          </div>
        </section>

        <aside className="panel orderbook-panel">
          <div className="panel-heading"><h2>Order Book</h2><span className="demo-tag">NOT CONNECTED</span></div>
          <div className="book-head"><span>PRICE</span><span>AMOUNT</span></div>
          <div className="book-empty">Order book data is not available from the current feed.</div>
          <div className="book-empty">No order book levels are displayed.</div>
          <div className="panel-heading trades-heading"><h2>Recent Trades</h2><Activity size={15} /></div>
          <div className="book-empty">Recent trade data is not connected.</div>
        </aside>
      </section>

      <section className={`bottom-grid ${activePage.toLowerCase()}-bottom-grid`} hidden={!['Overview', 'Intelligence'].includes(activePage)}>
        <AgentActivityPanel resource={resources.agents} />
        <div className="panel agents-panel">
          <div className="panel-heading"><h2>Public system capabilities</h2><span className="demo-tag">READ ONLY</span></div>
          <div className="agent-list">
            <div><span className="agent-dot" /> DexScreener indexed discovery <small>ON REQUEST BY OWNER</small></div>
            <div><span className="agent-dot" /> Market analysis <small>CONTROLLED CYCLE</small></div>
            <div><span className="agent-dot" /> Token safety <small>UNKNOWN PRESERVED</small></div>
          </div>
          {owner.session.status === 'authenticated' && owner.privateData.portfolio?.data && (
            <div className="agent-list" aria-label="Authenticated paper account summary">
              <div><span className="agent-dot" /> Paper starting balance <small>{formatUsd(owner.privateData.portfolio.data.starting_balance_usd)}</small></div>
              <div><span className="agent-dot" /> Paper cash balance <small>{formatUsd(owner.privateData.portfolio.data.paper_balance_usd)}</small></div>
              <div><span className="agent-dot" /> Configured (.env) <small>{formatUsd(owner.privateData.portfolio.data.configured_starting_balance_usd)}</small></div>
            </div>
          )}
          <div className="agent-foot">Public visitors cannot trigger provider checks or intelligence cycles.</div>
        </div>
      </section>

      <section className="dashboard-api-grid" aria-label="Public NEXUS backend data" hidden={activePage !== 'Intelligence'}>
        <DiscoveryPanel resource={resources.discovery} />
        <SafetyPanel resource={resources.safety} />
      </section>

      {['Portfolio', 'Audit'].includes(activePage) && <section className="owner-dashboard-wrap" aria-label={`Private owner ${activePage.toLowerCase()} dashboard`}>
        <OwnerDashboard owner={owner} view={activePage} />
      </section>}
      {activePage === 'Customer Account' && <section className="owner-dashboard-wrap" aria-label="Customer paper account">
        <CustomerAccount />
      </section>}

      <footer className="footer">
        <span>NEXUS AI <span className="footer-muted">· INTELLIGENCE TERMINAL</span></span>
        <span><ShieldCheck size={13} /> {modeLabel} · {executionLabel}</span>
        <span>MARKET DATA: {connectionStatus === 'live' ? 'LIVE BINANCE FEED' : connectionLabels[connectionStatus] ?? 'FEED STATUS UNKNOWN'}</span>
        <a className="telegram-link" href="https://t.me/NEXUS095_AI_bot" target="_blank" rel="noopener noreferrer" aria-label="Open the NEXUS AI Telegram bot">
          <Send size={15} aria-hidden="true" /> <span>Open Telegram bot</span>
        </a>
      </footer>

      {activePopover === 'search' && (
        <section className="floating-panel search-panel" role="dialog" aria-label="Search dashboard">
          <div className="popover-heading"><strong>Search dashboard</strong><button type="button" aria-label="Close search" onClick={() => setActivePopover(null)}><X size={15} /></button></div>
          <div className="search-input-wrap">
            <Search size={16} />
            <input
              autoFocus
              type="search"
              value={searchQuery}
              placeholder="Search markets and dashboard content"
              onChange={(event) => setSearchQuery(event.target.value)}
              aria-label="Search markets and dashboard content"
            />
            {searchQuery && <button type="button" aria-label="Clear search" onClick={() => setSearchQuery('')}><X size={14} /></button>}
          </div>
          <div className="search-results" aria-live="polite">
            {!searchQuery.trim() ? (
              <p className="popover-note">Search supported markets, pages and visible panels.</p>
            ) : searchResults.length === 0 ? (
              <p className="empty-search">No dashboard results match “{searchQuery}”.</p>
            ) : searchResults.map((item) => {
              const quote = item.category === 'Market' ? marketData[item.key] : null
              const quoteText = quote && Number.isFinite(Number(quote.price))
                ? formatUsd(Number(quote.price))
                : item.category === 'Market' ? 'Waiting for live quote' : item.category
              return (
                <button className="search-result" type="button" key={`${item.category}-${item.label}`} onClick={() => chooseSearchResult(item)}>
                  <span><strong>{item.label ?? item.symbol}</strong><small>{item.name ?? item.page ?? item.category}</small></span>
                  <span className="search-result-meta">{quoteText}</span>
                </button>
              )
            })}
          </div>
        </section>
      )}

      {activePopover === 'notifications' && (
        <section className="floating-panel notification-panel" role="dialog" aria-label="Notifications">
          <div className="popover-heading"><strong>Notifications</strong><button type="button" aria-label="Close notifications" onClick={() => setActivePopover(null)}><X size={15} /></button></div>
          <div className={`notification-status notification-${backendState}`}>
            <span className="notification-indicator" />
            <div><strong>Backend API</strong><small>{backendLabel}</small><small>{resources.status.error ?? (resources.status.updatedAt ? `Status checked ${new Date(resources.status.updatedAt).toLocaleString()}` : 'Status has not loaded.')}</small></div>
          </div>
          <div className={`notification-status notification-${backendStreamConnected ? 'live' : 'disconnected'}`}>
            <span className="notification-indicator" />
            <div><strong>Binance market stream</strong><small>{backendStatus?.binance_stream ? backendStreamConnected ? 'Connected' : 'Disconnected' : 'Status unavailable'}</small><small>Dashboard WebSocket: {connectionLabels[connectionStatus] ?? 'unknown'}</small><small>{eventTimeLabel(lastEventTime)}</small></div>
          </div>
          <p className="popover-note">No other application notifications are available.</p>
        </section>
      )}

      {activePopover === 'settings' && (
        <section className="floating-panel settings-panel" role="dialog" aria-label="Display settings">
          <div className="popover-heading"><strong>Display settings</strong><button type="button" aria-label="Close settings" onClick={() => setActivePopover(null)}><X size={15} /></button></div>
          <label className="setting-option">
            <span><strong>Compact market strip</strong><small>Use less vertical space for market quotes.</small></span>
            <input
              type="checkbox"
              checked={compactMarketStrip}
              onChange={(event) => setCompactMarketStrip(event.target.checked)}
            />
          </label>
          <p className="popover-note">Saved in this browser only. System and trading settings are not editable here.</p>
        </section>
      )}
    </main>
  )
}

export default App
