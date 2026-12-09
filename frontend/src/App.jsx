import { useState } from 'react'
import useMarketStream from './hooks/useMarketStream'
import {
Activity, Bell, ChevronDown, Command, LayoutDashboard,
Search, Settings2, ShieldCheck, Wallet, Zap,
ArrowUpRight, ArrowDownRight
} from 'lucide-react'
import './App.css'
import MarketChart from './components/MarketChart'

const marketDefinitions = [
  { symbol: 'BTC/USDT', key: 'BTCUSDT' },
  { symbol: 'ETH/USDT', key: 'ETHUSDT' },
  { symbol: 'SOL/USDT', key: 'SOLUSDT' },
  { symbol: 'BNB/USDT', key: 'BNBUSDT' },
  { symbol: 'XRP/USDT', key: 'XRPUSDT' },
]

function App() {
const [activePage, setActivePage] = useState('Terminal')
const { marketData, candles, connectionStatus } = useMarketStream()

return (
<main className="nexus">
<header className="topbar">
<div className="brand">
<div className="brand-mark"><Command size={21} /></div>
<div>
<div className="brand-name">NEXUS<span>AI</span></div>
<div className="brand-sub">INTELLIGENCE TERMINAL</div>
</div>
</div>

    <nav className="main-nav" aria-label="Main navigation">
      <button className={`nav-item ${activePage === 'Terminal' ? 'active' : ''}`} onClick={() => setActivePage('Terminal')}><LayoutDashboard size={16} /> Terminal</button>
      <button className={`nav-item ${activePage === 'Markets' ? 'active' : ''}`} onClick={() => setActivePage('Markets')}><Activity size={16} /> Markets</button>
      <button className={`nav-item ${activePage === 'Portfolio' ? 'active' : ''}`} onClick={() => setActivePage('Portfolio')}><Wallet size={16} /> Portfolio</button>
    </nav>

    <div className="top-actions">
      <div className="system-status"><span /> SYSTEM ONLINE</div>
      <div className="paper-badge"><ShieldCheck size={14} /> PAPER MODE</div>
      <button className="icon-button" aria-label="Search"><Search size={18} /></button>
      <button className="icon-button" aria-label="Notifications"><Bell size={18} /></button>
      <button className="profile-button"><Settings2 size={17} /><ChevronDown size={14} /></button>
    </div>
  </header>

  <section className="ticker">
    <div className="ticker-label"><Activity size={14} /> MARKET WATCH</div>
    {marketDefinitions.map((market) => {
      const live = marketData[market.key]
      const changeValue = live ? Number(live.price_change_percent) : null
      const up = changeValue !== null && changeValue >= 0
      const price = live
        ? `$${Number(live.price).toLocaleString('en-US', {
            minimumFractionDigits: 2,
            maximumFractionDigits: 4,
          })}`
        : '—'
      const change = changeValue === null
        ? 'UNAVAILABLE'
        : `${changeValue > 0 ? '+' : ''}${changeValue.toFixed(2)}%`

      return (
        <div className="ticker-item" key={market.symbol}>
          <span>{market.symbol}</span>
          <strong>{price}</strong>
          <span className={changeValue === null ? '' : up ? 'positive' : 'negative'}>
            {change}
          </span>
        </div>
      )
    })}
    <div className="demo-label">{connectionStatus === "live" ? "LIVE BINANCE DATA" : connectionStatus.toUpperCase()}</div>
  </section>

  <section className="page-heading">
    <div>
      <div className="eyebrow">COMMAND CENTRE / OVERVIEW</div>
      <h1>{activePage === 'Terminal' ? 'Trading Terminal' : activePage}</h1>
      <p>Market intelligence and portfolio operations.</p>
    </div>
    <div className="heading-actions">
      <span className="mode-label"><ShieldCheck size={15} /> LIVE EXECUTION DISABLED</span>
      <button className="workspace-button">Main Workspace <ChevronDown size={15} /></button>
    </div>
  </section>

  <section className={`workspace ${activePage.toLowerCase()}-workspace`} hidden={activePage === "Portfolio"}>
    <aside className="panel order-panel" hidden={activePage === "Markets"}>
      <div className="panel-heading">
        <h2>Order Entry</h2>
        <Settings2 size={16} />
      </div>
      <div className="asset-selector">
        <span className="asset-icon">₿</span>
        <div><strong>BTC / USDT</strong><small>Bitcoin</small></div>
        <ChevronDown size={16} />
      </div>
      <div className="demo-notice">PAPER TRADING SIMULATION</div>
      <div className="field-label">ORDER TYPE</div>
      <div className="order-types"><span className="selected">Market</span><span>Limit</span></div>
      <div className="field-label">AMOUNT (USDT)</div>
      <div className="input-placeholder">Enter amount</div>
      <div className="field-label">RISK ALLOCATION</div>
      <div className="input-placeholder">1.0% of portfolio</div>
      <div className="risk-note"><ShieldCheck size={15} /> Risk controls will be connected to Risk Command.</div>
      <div className="order-actions">
        <button className="buy-button" disabled>Buy — Paper</button>
        <button className="sell-button" disabled>Sell — Paper</button>
      </div>
      <small className="disabled-note">Order controls are not connected yet.</small>
    </aside>

    <section className="panel chart-panel">
      <div className="panel-heading">
        <div><h2>BTC / USDT</h2><small>Bitcoin · Market overview</small></div>
        <div className="chart-price">
          <strong>
            {marketData.BTCUSDT
              ? `$${Number(marketData.BTCUSDT.price).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`
              : '—'}
          </strong>
          <span className={
            marketData.BTCUSDT
              ? Number(marketData.BTCUSDT.price_change_percent) >= 0 ? 'positive' : 'negative'
              : ''
          }>
            {marketData.BTCUSDT
              ? `${Number(marketData.BTCUSDT.price_change_percent) > 0 ? '+' : ''}${Number(marketData.BTCUSDT.price_change_percent).toFixed(2)}%`
              : 'WAITING FOR DATA'}
          </span>
        </div>
      </div>
<div className="chart-toolbar">
        <span className="selected">15m</span><span>1H</span><span>4H</span><span>1D</span>
        <span className="chart-demo">LIVE 1M CANDLES</span>
      </div>
      <div className="chart-container">
        <MarketChart candles={candles} />
      </div>
    </section>

    <aside className="panel orderbook-panel">
      <div className="panel-heading"><h2>Order Book</h2><span className="demo-tag">DEMO</span></div>
      <div className="book-head"><span>PRICE (USDT)</span><span>AMOUNT</span></div>
      <div className="book-empty">Order book data not connected.</div>
      <div className="book-divider">96,420.50 <small>DEMO REFERENCE PRICE</small></div>
      <div className="book-empty">Waiting for market data feed.</div>
      <div className="panel-heading trades-heading"><h2>Recent Trades</h2><Zap size={15} /></div>
      <div className="book-empty">No live trades available.</div>
    </aside>
  </section>

  <section className={`bottom-grid ${activePage.toLowerCase()}-bottom-grid`} hidden={activePage === "Markets"}>
    <div className="panel positions-panel">
      <div className="panel-heading"><h2>Portfolio & Positions</h2><span className="demo-tag">PAPER ACCOUNT</span></div>
      <div className="empty-state"><Wallet size={25} /><strong>No open positions</strong><span>Paper portfolio integration is pending.</span></div>
    </div>
    <div className="panel agents-panel" hidden={activePage === "Portfolio"}>
      <div className="panel-heading"><h2>NEXUS Intelligence</h2><span className="demo-tag">AGENT STATUS</span></div>
      <div className="agent-list">
        <div><span className="agent-dot" /> Token Discovery <small>MODULE</small></div>
        <div><span className="agent-dot" /> Market Analyst <small>MODULE</small></div>
        <div><span className="agent-dot" /> Wallet Intelligence <small>MODULE</small></div>
        <div><span className="agent-dot" /> Arbitrage Engine <small>MODULE</small></div>
      </div>
      <div className="agent-foot">Agent activity monitoring is not connected yet.</div>
    </div>
  </section>

  <footer className="footer">
    <span>NEXUS AI <span className="footer-muted">· INTELLIGENCE TERMINAL</span></span>
    <span><ShieldCheck size={13} /> PAPER MODE · LIVE TRADING DISABLED</span>
    <span>MARKET DATA: {connectionStatus === "live" ? "LIVE BINANCE FEED" : "WAITING FOR LIVE FEED"}</span>
  </footer>
</main>
)
}

export default App
