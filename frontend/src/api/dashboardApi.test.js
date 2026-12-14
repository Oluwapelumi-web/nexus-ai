import test from 'node:test'
import assert from 'node:assert/strict'

import {
  DASHBOARD_ENDPOINTS,
  DashboardApiError,
  failedResource,
  requestDashboardEndpoint,
  successfulResource,
} from './dashboardApi.js'
import { getQuoteFreshness } from '../dashboardLogic.js'

function response(payload, { ok = true, status = 200 } = {}) {
  return { ok, status, json: async () => payload }
}

test('public read-only endpoints are listed without private routes or a fixed host', () => {
  assert.deepEqual(Object.keys(DASHBOARD_ENDPOINTS), [
    'status', 'market', 'discovery', 'safety', 'agents', 'intelligenceCycle',
  ])
  assert.ok(!Object.values(DASHBOARD_ENDPOINTS).includes('/api/portfolio'))
  assert.ok(!Object.values(DASHBOARD_ENDPOINTS).includes('/api/performance'))
  assert.ok(Object.values(DASHBOARD_ENDPOINTS).every((path) => path.startsWith('/api/')))
  assert.ok(Object.values(DASHBOARD_ENDPOINTS).every((path) => !path.includes('://')))
})

test('parses a successful market endpoint envelope', async () => {
  const payload = {
    status: 'available',
    source: 'Binance WebSocket market stream',
    data: {
      supported_symbols: ['BTCUSDT'], stream_intervals: ['1m'],
      tickers: [{ symbol: 'BTCUSDT', price: '64000', timestamp: '2026-12-10T00:00:00Z' }],
      latest_candles: [], candle_history_available: false, stream_connected: true,
    },
  }
  const parsed = await requestDashboardEndpoint('/api/market', {
    fetchImpl: async (path, options) => {
      assert.equal(path, '/api/market')
      assert.equal(options.method, 'GET')
      return response(payload)
    },
  })
  assert.deepEqual(parsed, payload)
})

test('preserves not-yet-run public discovery and activity states', async () => {
  const notRun = { status: 'not_yet_run', data: null, reason: 'No intelligence cycle is available.' }
  assert.deepEqual(await requestDashboardEndpoint('/api/discovery', {
    fetchImpl: async () => response(notRun),
  }), notRun)
  const agents = { status: 'available', data: [{ agent: 'token_discovery', state: 'READY' }] }
  assert.deepEqual(await requestDashboardEndpoint('/api/agents', {
    fetchImpl: async () => response(agents),
  }), agents)
})

test('preserves actual UNKNOWN/BLOCKED safety results and incomplete coverage', async () => {
  const safety = {
    status: 'available',
    data: [{
      token_address: 'MintA', status: 'UNKNOWN', cycle_status: 'BLOCKED',
      inspection: {
        lp_locked_or_burned: null,
        evidence: { pool_inventory: { coverage_complete: false, pool_count: 2 } },
      },
    }],
  }
  assert.deepEqual(await requestDashboardEndpoint('/api/safety', {
    fetchImpl: async () => response(safety),
  }), safety)
})

test('handles HTTP 503 and malformed response envelopes', async () => {
  await assert.rejects(
    requestDashboardEndpoint('/api/market', {
      fetchImpl: async () => response({
        detail: { status: 'unavailable', data: null, reason: 'stream offline' },
      }, { ok: false, status: 503 }),
    }),
    (error) => error instanceof DashboardApiError
      && error.statusCode === 503
      && error.message === 'stream offline',
  )
  await assert.rejects(
    requestDashboardEndpoint('/api/safety', {
      fetchImpl: async () => response({ status: 'available' }),
    }),
    /expected envelope/,
  )
})

test('one endpoint failure preserves old data as stale and a later response recovers it', () => {
  const previous = successfulResource({ status: 'available', data: { tickers: ['cached'] } }, 100)
  const failed = failedResource(previous, new Error('connection lost'), 200)
  assert.equal(failed.stale, true)
  assert.deepEqual(failed.data, { tickers: ['cached'] })
  assert.equal(failed.error, 'connection lost')

  const recovered = successfulResource({ status: 'available', data: { tickers: ['fresh'] } }, 300)
  assert.equal(recovered.stale, false)
  assert.deepEqual(recovered.data, { tickers: ['fresh'] })
})

test('failure of one endpoint does not discard another endpoint success', async () => {
  const results = await Promise.allSettled([
    requestDashboardEndpoint('/api/market', {
      fetchImpl: async () => { throw new Error('network down') },
    }),
    requestDashboardEndpoint('/api/status', {
      fetchImpl: async () => response({ status: 'available', data: { backend: 'available' } }),
    }),
  ])
  assert.equal(results[0].status, 'rejected')
  assert.equal(results[1].status, 'fulfilled')
  assert.equal(results[1].value.data.backend, 'available')
})

test('aborted requests propagate cancellation for component cleanup', async () => {
  const controller = new AbortController()
  let signalReceived
  const request = requestDashboardEndpoint('/api/status', {
    signal: controller.signal,
    fetchImpl: (_path, options) => {
      signalReceived = options.signal
      return new Promise((_resolve, reject) => {
        options.signal.addEventListener('abort', () => {
          const error = new Error('aborted')
          error.name = 'AbortError'
          reject(error)
        }, { once: true })
      })
    },
  })
  controller.abort()
  await assert.rejects(request, (error) => error.name === 'AbortError')
  assert.equal(signalReceived, controller.signal)
})

test('unavailable quote and aged market event are not labeled fresh', () => {
  assert.equal(getQuoteFreshness(null, 100_000), 'unavailable')
  assert.equal(getQuoteFreshness({ price: '12', event_time: 1_000 }, 100_000), 'stale')
  assert.equal(getQuoteFreshness({ price: '12', event_time: 99_000 }, 100_000), 'fresh')
  assert.equal(getQuoteFreshness({ price: '12' }, 100_000), 'timestamp_unknown')
})
