import test from 'node:test'
import assert from 'node:assert/strict'

import {
  calculateRiskPreview,
  DASHBOARD_SEARCH_ITEMS,
  getQuoteFreshness,
  getPrimaryDiscoveryPool,
  MARKET_DEFINITIONS,
  filterSortPage,
  mergeCandleSnapshots,
  mergeLiveCandles,
  mergeTickerSnapshots,
  normalizeAgentActivity,
  searchDashboardItems,
} from './dashboardLogic.js'

test('market choices match the configured feed symbols', () => {
  assert.deepEqual(MARKET_DEFINITIONS.map((market) => market.key), [
    'BTCUSDT', 'ETHUSDT', 'SOLUSDT',
  ])
  assert.equal(MARKET_DEFINITIONS.some((market) => market.key === 'BNBUSDT'), false)
  assert.equal(MARKET_DEFINITIONS.some((market) => market.key === 'XRPUSDT'), false)
})

test('dashboard search filters available markets and displayed content', () => {
  const items = [
    ...MARKET_DEFINITIONS.map((market) => ({ ...market, category: 'Market' })),
    ...DASHBOARD_SEARCH_ITEMS,
  ]
  assert.deepEqual(searchDashboardItems('sol/usdt', items).map((item) => item.key), ['SOLUSDT'])
  assert.ok(searchDashboardItems('portfolio', items).some((item) => item.page === 'Portfolio'))
  assert.ok(searchDashboardItems('customer', items).some((item) => item.page === 'Customer Account'))
  assert.deepEqual(searchDashboardItems('not present', items), [])
  const validPages = new Set(['Overview', 'Markets', 'Intelligence', 'Portfolio', 'Audit', 'Customer Account'])
  for (const item of DASHBOARD_SEARCH_ITEMS) {
    assert.ok(validPages.has(item.page), `Unexpected search target page: ${item.page}`)
  }
})

test('agent activity accepts backend record maps and list responses', () => {
  const first = { agent: 'token_discovery', state: 'COMPLETED' }
  const second = { agent: 'risk_command', state: 'BLOCKED' }
  assert.deepEqual(normalizeAgentActivity({ data: {
    token_discovery: first,
    risk_command: second,
  } }), [first, second])
  assert.deepEqual(normalizeAgentActivity({ data: [first, second] }), [first, second])
  assert.equal(normalizeAgentActivity({ data: null }), null)
})

test('risk preview calculates amount from valid inputs', () => {
  assert.deepEqual(calculateRiskPreview('250', '2.5'), {
    errors: {}, riskAmount: 6.25,
  })
  assert.equal(calculateRiskPreview('80', '0').riskAmount, 0)
})

test('risk preview rejects empty, malformed, negative and out-of-range values', () => {
  for (const [amount, risk] of [
    ['', '1'], ['abc', '1'], ['-2', '1'], ['10', '-1'], ['10', '100.01'],
  ]) {
    assert.equal(calculateRiskPreview(amount, risk).riskAmount, null)
  }
  assert.ok(calculateRiskPreview('10', '101').errors.risk)
  assert.ok(calculateRiskPreview('10', '1;').errors.risk)
})

test('risk preview rejects a number that parses to infinity', () => {
  const result = calculateRiskPreview('1e309', '100')
  assert.equal(result.riskAmount, null)
  assert.ok(result.errors.amount)
})

test('newer WebSocket quotes win over API cache and cached candles fill missing history', () => {
  const merged = mergeTickerSnapshots(
    [{ symbol: 'BTCUSDT', price: '10', event_time: 10 }],
    { BTCUSDT: { symbol: 'BTCUSDT', price: '11', event_time: 20 } },
  )
  assert.equal(merged.BTCUSDT.price, '11')
  assert.equal(getQuoteFreshness(merged.BTCUSDT, 20), 'fresh')

  const candles = mergeCandleSnapshots(
    [{ symbol: 'ETHUSDT', candle: { time: 2, close: 2 } }],
    { ETHUSDT: [{ time: 1, close: 1 }] },
  )
  assert.deepEqual(candles.ETHUSDT.map((candle) => candle.time), [1, 2])
})

test('live candles replace matching historical buckets and remain ordered', () => {
  assert.deepEqual(mergeLiveCandles(
    [{ time: 1, close: 10 }, { time: 2, close: 20 }],
    [{ time: 2, close: 21 }, { time: 3, close: 30 }],
  ), [{ time: 1, close: 10 }, { time: 2, close: 21 }, { time: 3, close: 30 }])
})

test('discovery filtering, sorting and pagination produce stable page results', () => {
  const records = [
    { token_address: 'token-a', pool_inventory: { pools: [{ token_symbol: 'AAA', liquidity_usd: 20, volume_24h_usd: 2 }] } },
    { token_address: 'token-b', pool_inventory: { pools: [{ token_symbol: 'BBB', liquidity_usd: 50, volume_24h_usd: 5 }] } },
    { token_address: 'token-c', pool_inventory: { pools: [{ token_symbol: 'CCC', liquidity_usd: 30, volume_24h_usd: 3 }] } },
  ]
  assert.deepEqual(filterSortPage(records, { sort: 'liquidity', pageSize: 2 }).items.map((item) => item.token_address), ['token-b', 'token-c'])
  assert.equal(filterSortPage(records, { query: 'bbb' }).total, 1)
  assert.deepEqual(filterSortPage(records, { sort: 'token', direction: 'asc', page: 2, pageSize: 2 }).items.map((item) => item.token_address), ['token-c'])
  assert.equal(filterSortPage(records, { query: 'missing' }).pageCount, 1)
  assert.equal(getPrimaryDiscoveryPool(records[1]).token_symbol, 'BBB')
})
