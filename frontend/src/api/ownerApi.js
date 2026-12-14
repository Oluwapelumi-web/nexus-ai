export class OwnerApiError extends Error {
  constructor(message, statusCode = null) {
    super(message)
    this.name = 'OwnerApiError'
    this.statusCode = statusCode
  }
}

async function request(path, {
  method = 'GET', body, csrfToken, signal, fetchImpl = globalThis.fetch,
} = {}) {
  let response
  try {
    response = await fetchImpl(path, {
      method,
      credentials: 'same-origin',
      headers: {
        Accept: 'application/json',
        ...(body ? { 'Content-Type': 'application/json' } : {}),
        ...(csrfToken ? { 'X-CSRF-Token': csrfToken } : {}),
      },
      ...(body ? { body: JSON.stringify(body) } : {}),
      signal,
    })
  } catch (error) {
    if (error?.name === 'AbortError') throw error
    throw new OwnerApiError('Could not connect to the NEXUS owner API.')
  }

  if (response.status === 204) return null
  let payload
  try {
    payload = await response.json()
  } catch {
    throw new OwnerApiError('The owner API returned an invalid response.', response.status)
  }
  if (!response.ok) {
    const reason = typeof payload?.detail === 'string'
      ? payload.detail
      : 'The owner request was rejected.'
    throw new OwnerApiError(reason, response.status)
  }
  return payload
}

export const getOwnerSession = (options) => request('/api/auth/session', options)

export const enrollOwnerDevice = (code, options) => request('/api/auth/enroll', {
  ...options, method: 'POST', body: { code },
})

export const revokeOwnerDevice = (csrfToken, options) => request('/api/auth/logout', {
  ...options, method: 'POST', csrfToken,
})

export const requestOwnerCycle = (csrfToken, options) => request('/api/owner/intelligence-cycle', {
  ...options, method: 'POST', csrfToken,
})
export const requestOwnerPaperCycle = (csrfToken, options) => request('/api/owner/paper-cycle', {
  ...options, method: 'POST', csrfToken,
})
export const requestOwnerBaselineAdjustment = (csrfToken, options) => request('/api/owner/portfolio/baseline-adjustment', {
  ...options, method: 'POST', csrfToken,
})

export const getOwnerPortfolio = (options) => request('/api/owner/portfolio', options)
export const getOwnerPerformance = (options) => request('/api/owner/performance', options)
export const getOwnerAgents = (options) => request('/api/owner/agents', options)
export const getOwnerCycle = (options) => request('/api/owner/intelligence-cycle', options)
export const getOwnerPaperCycle = (options) => request('/api/owner/paper-cycle', options)
export const getOwnerCycleHistory = (options) => request('/api/owner/cycle-history', options)
