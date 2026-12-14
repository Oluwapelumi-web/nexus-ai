export const CHART_INTERVALS = ['1m', '5m', '15m', '1h', '4h', '1d']

export async function getCandleHistory(symbol, interval, { fetchImpl = globalThis.fetch, signal } = {}) {
  if (!/^(BTC|ETH|SOL)USDT$/.test(symbol) || !CHART_INTERVALS.includes(interval)) {
    throw new Error('Unsupported chart market or interval.')
  }
  const query = new URLSearchParams({ symbol, interval, limit: '300' })
  let response
  try {
    response = await fetchImpl(`/api/candles?${query}`, {
      headers: { Accept: 'application/json' }, signal,
    })
  } catch (error) {
    if (error?.name === 'AbortError') throw error
    throw new Error('Could not connect to candle history.', { cause: error })
  }
  let payload
  try {
    payload = await response.json()
  } catch {
    throw new Error('Candle history returned an invalid response.')
  }
  if (!response.ok) {
    throw new Error(typeof payload?.detail === 'string' ? payload.detail : 'Candle history is unavailable.')
  }
  if (!Array.isArray(payload?.data)) throw new Error('Candle history did not match the expected response.')
  return payload.data
}
