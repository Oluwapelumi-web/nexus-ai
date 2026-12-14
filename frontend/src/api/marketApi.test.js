import assert from 'node:assert/strict'
import test from 'node:test'
import { CHART_INTERVALS, getCandleHistory } from './marketApi.js'

const response = (payload, status = 200) => ({
  ok: status >= 200 && status < 300,
  status,
  json: async () => payload,
})

test('chart history requests only supported configured markets and intervals', async () => {
  let call
  const candles = [{ time: 1, open: 2, high: 3, low: 1, close: 2, volume: 4 }]
  assert.deepEqual(await getCandleHistory('SOLUSDT', '15m', {
    fetchImpl: async (path, options) => { call = { path, options }; return response({ data: candles }) },
  }), candles)
  assert.match(call.path, /symbol=SOLUSDT&interval=15m&limit=300/)
  assert.deepEqual(CHART_INTERVALS, ['1m', '5m', '15m', '1h', '4h', '1d'])
  await assert.rejects(getCandleHistory('DOGEUSDT', '1m'), /Unsupported chart market/)
  await assert.rejects(getCandleHistory('BTCUSDT', '2m'), /Unsupported chart market/)
})

test('chart history returns useful HTTP and malformed-response errors', async () => {
  await assert.rejects(getCandleHistory('BTCUSDT', '1m', {
    fetchImpl: async () => response({ detail: 'Candle history is temporarily unavailable.' }, 503),
  }), /temporarily unavailable/)
  await assert.rejects(getCandleHistory('BTCUSDT', '1m', {
    fetchImpl: async () => response({ data: null }),
  }), /expected response/)
})
