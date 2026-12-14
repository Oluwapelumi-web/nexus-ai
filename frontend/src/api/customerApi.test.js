import assert from 'node:assert/strict'
import test from 'node:test'

import {
  CustomerApiError,
  getCustomerPaperCycle,
  getCustomerDiscovery,
  getCustomerPortfolio,
  loginCustomer,
  registerCustomer,
  runCustomerPaperCycle,
  runCustomerPaperOrder,
  runCustomerIntelligenceCycle,
  setCustomerStartingBalance,
} from './customerApi.js'

const response = (payload, status = 200) => ({
  ok: status >= 200 && status < 300,
  status,
  json: async () => payload,
})

test('customer API sends same-origin registration and owner-scoped CSRF requests', async () => {
  const calls = []
  const fetchImpl = async (path, options) => {
    calls.push({ path, options })
    return response({ status: 'available' })
  }
  await registerCustomer('customer@example.test', 'long-password-123', 1500, { fetchImpl })
  await loginCustomer('customer@example.test', 'long-password-123', { fetchImpl })
  await setCustomerStartingBalance('csrf', 1800, { fetchImpl })
  await getCustomerPortfolio({ fetchImpl })
  await getCustomerPaperCycle({ fetchImpl })
  await getCustomerDiscovery({ fetchImpl })
  await runCustomerPaperCycle('csrf-cycle', 'client-cycle-key-0001', { fetchImpl })

  assert.equal(calls[0].path, '/api/customer/register')
  assert.deepEqual(JSON.parse(calls[0].options.body), {
    email: 'customer@example.test', password: 'long-password-123', starting_balance_usd: 1500,
  })
  assert.equal(calls[0].options.credentials, 'same-origin')
  assert.equal(calls[2].path, '/api/customer/portfolio/starting-balance')
  assert.equal(calls[2].options.headers['X-CSRF-Token'], 'csrf')
  assert.equal(calls[3].path, '/api/customer/portfolio')
  assert.equal(calls[4].path, '/api/customer/paper-cycle')
  assert.equal(calls[5].path, '/api/customer/discovery')
  assert.equal(calls[6].path, '/api/customer/paper-cycle')
  assert.equal(calls[6].options.method, 'POST')
  assert.equal(calls[6].options.headers['X-CSRF-Token'], 'csrf-cycle')
  assert.equal(calls[6].options.headers['Idempotency-Key'], 'client-cycle-key-0001')
  await runCustomerIntelligenceCycle('csrf-discovery', 'client-discovery-key-0003', { fetchImpl })
  assert.equal(calls[7].path, '/api/customer/intelligence-cycle')
  assert.equal(calls[7].options.headers['X-CSRF-Token'], 'csrf-discovery')
  assert.equal(calls[7].options.headers['Idempotency-Key'], 'client-discovery-key-0003')
  await runCustomerPaperOrder('csrf-order', 'token-address', 'client-order-key-0002', { fetchImpl })
  assert.equal(calls[8].path, '/api/customer/paper-order')
  assert.equal(JSON.parse(calls[8].options.body).token_address, 'token-address')
  assert.equal(calls[8].options.headers['X-CSRF-Token'], 'csrf-order')
  assert.equal(calls[8].options.headers['Idempotency-Key'], 'client-order-key-0002')
})

test('customer API surfaces authorization and validation errors', async () => {
  await assert.rejects(
    getCustomerPortfolio({ fetchImpl: async () => response({ detail: 'Customer authentication required.' }, 401) }),
    (error) => error instanceof CustomerApiError && error.statusCode === 401,
  )
})
