export const MARKET_DEFINITIONS = [
  { symbol: 'BTC/USDT', key: 'BTCUSDT', name: 'Bitcoin', icon: '₿' },
  { symbol: 'ETH/USDT', key: 'ETHUSDT', name: 'Ethereum', icon: 'Ξ' },
  { symbol: 'SOL/USDT', key: 'SOLUSDT', name: 'Solana', icon: '◎' },
]

export const DASHBOARD_SEARCH_ITEMS = [
  { label: 'Overview', category: 'Page', page: 'Overview' },
  { label: 'Markets', category: 'Page', page: 'Markets' },
  { label: 'Intelligence', category: 'Page', page: 'Intelligence' },
  { label: 'Portfolio', category: 'Page', page: 'Portfolio' },
  { label: 'Audit', category: 'Page', page: 'Audit' },
  { label: 'Customer Account', category: 'Page', page: 'Customer Account' },
  { label: 'Owner dashboard', category: 'Page', page: 'Portfolio' },
  { label: 'Solana Discovery', category: 'Data', page: 'Intelligence' },
  { label: 'Token Safety', category: 'Data', page: 'Intelligence' },
  { label: 'Portfolio', category: 'Data', page: 'Portfolio' },
  { label: 'Performance', category: 'Data', page: 'Audit' },
  { label: 'Order Entry', category: 'Panel', page: 'Overview' },
  { label: 'Market / Limit order type', category: 'Control', page: 'Overview' },
  { label: 'Risk Allocation', category: 'Control', page: 'Overview' },
  { label: 'Order Book', category: 'Panel', page: 'Markets' },
  { label: 'Recent Trades', category: 'Panel', page: 'Markets' },
  { label: 'NEXUS Intelligence', category: 'Panel', page: 'Intelligence' },
]

export function normalizeAgentActivity(resource) {
  const value = resource?.data
  const agents = Array.isArray(value)
    ? value
    : value && typeof value === 'object'
      ? Object.values(value)
      : null
  return agents?.filter((agent) => agent && typeof agent === 'object') ?? null
}

export function searchDashboardItems(query, items) {
  const normalized = query.trim().toLocaleLowerCase()
  if (!normalized) return []
  return items.filter((item) => (
    `${item.label} ${item.category} ${item.symbol ?? ''} ${item.name ?? ''}`
      .toLocaleLowerCase()
      .includes(normalized)
  ))
}

function parseNonnegativeDecimal(value) {
  if (typeof value !== 'string' || !/^[+]?(?:\d+\.?\d*|\.\d+)(?:e[+-]?\d+)?$/i.test(value.trim())) {
    return null
  }
  const number = Number(value)
  return Number.isFinite(number) ? number : null
}

export function calculateRiskPreview(amountInput, riskInput) {
  const errors = {}
  const amount = parseNonnegativeDecimal(amountInput)
  const riskPercentage = parseNonnegativeDecimal(riskInput)

  if (amount === null || amount <= 0) {
    errors.amount = 'Enter a valid amount greater than zero.'
  }
  if (riskPercentage === null || riskPercentage < 0 || riskPercentage > 100) {
    errors.risk = 'Enter a risk percentage from 0 to 100.'
  }

  const riskAmount = amount !== null && amount > 0
    && riskPercentage !== null && riskPercentage >= 0 && riskPercentage <= 100
    ? amount * (riskPercentage / 100)
    : null

  if (riskAmount !== null && !Number.isFinite(riskAmount)) {
    errors.amount = 'Amount is too large to calculate a preview.'
  }

  return {
    errors,
    riskAmount: Object.keys(errors).length === 0 ? riskAmount : null,
  }
}

export function formatUsd(value) {
  if (!Number.isFinite(value)) return '—'
  return new Intl.NumberFormat('en-US', {
    style: 'currency', currency: 'USD', maximumFractionDigits: 2,
  }).format(value)
}

export const MARKET_STALE_AFTER_MS = 90_000

export function getMarketEventTime(event) {
  if (Number.isFinite(event?.event_time)) return event.event_time
  if (typeof event?.timestamp === 'string') {
    const parsed = Date.parse(event.timestamp)
    return Number.isFinite(parsed) ? parsed : null
  }
  return null
}

export function getQuoteFreshness(event, now = Date.now()) {
  if (!event || !Number.isFinite(Number(event.price))) return 'unavailable'
  const eventTime = getMarketEventTime(event)
  if (eventTime === null || eventTime > now + 30_000) return 'timestamp_unknown'
  return now - eventTime > MARKET_STALE_AFTER_MS ? 'stale' : 'fresh'
}

export function mergeTickerSnapshots(cachedTickers = [], websocketTickers = {}) {
  const merged = {}
  for (const ticker of cachedTickers) {
    if (typeof ticker?.symbol === 'string') merged[ticker.symbol] = ticker
  }
  for (const [symbol, ticker] of Object.entries(websocketTickers)) {
    const cachedTime = getMarketEventTime(merged[symbol]) ?? -1
    const websocketTime = getMarketEventTime(ticker) ?? -1
    if (!merged[symbol] || websocketTime >= cachedTime) merged[symbol] = ticker
  }
  return merged
}

export function mergeCandleSnapshots(cachedEvents = [], websocketCandles = {}) {
  const merged = Object.fromEntries(
    Object.entries(websocketCandles).map(([symbol, candles]) => [
      symbol,
      new Map((Array.isArray(candles) ? candles : []).map((candle) => [candle.time, candle])),
    ]),
  )
  for (const event of cachedEvents) {
    const symbol = event?.symbol
    const candle = event?.candle
    if (typeof symbol !== 'string' || !Number.isFinite(candle?.time)) continue
    if (!merged[symbol]) merged[symbol] = new Map()
    if (!merged[symbol].has(candle.time)) merged[symbol].set(candle.time, candle)
  }
  return Object.fromEntries(Object.entries(merged).map(([symbol, candles]) => [
    symbol,
    [...candles.values()].sort((first, second) => first.time - second.time).slice(-300),
  ]))
}

export function mergeLiveCandles(history = [], live = []) {
  const merged = new Map()
  for (const candle of history) if (Number.isFinite(candle?.time)) merged.set(candle.time, candle)
  for (const candle of live) if (Number.isFinite(candle?.time)) merged.set(candle.time, candle)
  return [...merged.values()].sort((first, second) => first.time - second.time).slice(-1000)
}

export function getPrimaryDiscoveryPool(record) {
  return (record?.pool_inventory?.pools ?? []).reduce((best, pool) => (
    best === null || Number(pool?.liquidity_usd) > Number(best?.liquidity_usd) ? pool : best
  ), null)
}

export function filterSortPage(records, {
  query = '', sort = 'liquidity', direction = 'desc', page = 1, pageSize = 8,
} = {}) {
  const normalized = query.trim().toLocaleLowerCase()
  const filtered = (Array.isArray(records) ? records : []).filter((record) => {
    const pools = record?.pool_inventory?.pools ?? []
    const terms = [record?.token_address, record?.status, ...pools.flatMap((pool) => [
      pool?.token_name, pool?.token_symbol, pool?.dex, pool?.pair_address,
    ])]
    return !normalized || terms.some((term) => String(term ?? '').toLocaleLowerCase().includes(normalized))
  })
  const metric = (record) => {
    if (sort === 'token') return String(record?.token_address ?? '').toLocaleLowerCase()
    const primary = getPrimaryDiscoveryPool(record)
    if (sort === 'volume') return Number(primary?.volume_24h_usd) || 0
    if (sort === 'price') return Number(primary?.price_usd) || 0
    return Number(primary?.liquidity_usd) || 0
  }
  filtered.sort((first, second) => {
    const left = metric(first)
    const right = metric(second)
    const result = typeof left === 'string' ? left.localeCompare(right) : left - right
    return direction === 'asc' ? result : -result
  })
  const safePageSize = Number.isInteger(pageSize) && pageSize > 0 ? pageSize : 8
  const pageCount = Math.max(1, Math.ceil(filtered.length / safePageSize))
  const currentPage = Math.min(Math.max(Number.isInteger(page) ? page : 1, 1), pageCount)
  const start = (currentPage - 1) * safePageSize
  return {
    items: filtered.slice(start, start + safePageSize),
    total: filtered.length,
    page: currentPage,
    pageCount,
  }
}
