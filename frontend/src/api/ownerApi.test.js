import assert from 'node:assert/strict'
import test from 'node:test'

import {
  getOwnerPortfolio,
  getOwnerSession,
  enrollOwnerDevice,
  revokeOwnerDevice,
  OwnerApiError,
  requestOwnerCycle,
  getOwnerPaperCycle,
  getOwnerCycleHistory,
  requestOwnerPaperCycle,
  requestOwnerBaselineAdjustment,
} from './ownerApi.js'

const ok = (payload, status = 200) => ({
  ok: status >= 200 && status < 300,
  status,
  json: async () => payload,
})

test('owner session and one-time device enrollment use same-origin credentials', async () => {
  let enrollmentRequest
  const fetchImpl = async (path, options) => {
    if (path === '/api/auth/session') {
      assert.equal(options.credentials, 'same-origin')
      return ok({ authenticated: false, csrf_token: null })
    }
    enrollmentRequest = { path, options }
    return ok({ authenticated: true, csrf_token: 'csrf-value' })
  }
  assert.equal((await getOwnerSession({ fetchImpl })).authenticated, false)
  assert.equal((await enrollOwnerDevice('one-time-code', { fetchImpl })).csrf_token, 'csrf-value')
  assert.equal(enrollmentRequest.path, '/api/auth/enroll')
  assert.deepEqual(JSON.parse(enrollmentRequest.options.body), { code: 'one-time-code' })
  assert.equal(enrollmentRequest.options.credentials, 'same-origin')
})

test('owner read and state-changing requests use protected paths and CSRF header', async () => {
  const requests = []
  const fetchImpl = async (path, options) => {
    requests.push({ path, options })
    return ok(path.endsWith('logout') ? null : { status: 'accepted' }, path.endsWith('logout') ? 204 : 202)
  }
  await getOwnerPortfolio({ fetchImpl })
  await requestOwnerCycle('csrf-secret', { fetchImpl })
  await requestOwnerPaperCycle('csrf-secret', { fetchImpl })
  await requestOwnerBaselineAdjustment('csrf-secret', { fetchImpl })
  await getOwnerPaperCycle({ fetchImpl })
  await getOwnerCycleHistory({ fetchImpl })
  await revokeOwnerDevice('csrf-secret', { fetchImpl })
  assert.equal(requests[0].path, '/api/owner/portfolio')
  assert.equal(requests[1].path, '/api/owner/intelligence-cycle')
  assert.equal(requests[1].options.headers['X-CSRF-Token'], 'csrf-secret')
  assert.equal(requests[2].path, '/api/owner/paper-cycle')
  assert.equal(requests[2].options.headers['X-CSRF-Token'], 'csrf-secret')
  assert.equal(requests[3].path, '/api/owner/portfolio/baseline-adjustment')
  assert.equal(requests[3].options.headers['X-CSRF-Token'], 'csrf-secret')
  assert.equal(requests[4].path, '/api/owner/paper-cycle')
  assert.equal(requests[5].path, '/api/owner/cycle-history')
  assert.equal(requests[6].path, '/api/auth/logout')
  assert.equal(requests[6].options.headers['X-CSRF-Token'], 'csrf-secret')
})

test('private endpoint rejection is surfaced for expired sessions', async () => {
  await assert.rejects(
    getOwnerPortfolio({ fetchImpl: async () => ok({ detail: 'Owner authentication required.' }, 401) }),
    (error) => error instanceof OwnerApiError && error.statusCode === 401,
  )
})
