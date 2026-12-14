export const DASHBOARD_ENDPOINTS = {
  status: '/api/status',
  market: '/api/market',
  discovery: '/api/discovery',
  safety: '/api/safety',
  agents: '/api/agents',
  intelligenceCycle: '/api/intelligence-cycle',
}

export class DashboardApiError extends Error {
  constructor(message, { statusCode = null, payload = null } = {}) {
    super(message)
    this.name = 'DashboardApiError'
    this.statusCode = statusCode
    this.payload = payload
  }
}

function getErrorPayload(payload) {
  if (payload && typeof payload === 'object' && payload.detail) {
    return payload.detail
  }
  return payload
}

function getPayloadReason(payload, fallback) {
  const detail = getErrorPayload(payload)
  return typeof detail?.reason === 'string' && detail.reason.trim()
    ? detail.reason
    : fallback
}

export async function requestDashboardEndpoint(path, {
  signal,
  fetchImpl = globalThis.fetch,
} = {}) {
  if (typeof fetchImpl !== 'function') {
    throw new DashboardApiError('Fetch is unavailable in this browser.')
  }

  let response
  try {
    response = await fetchImpl(path, {
      method: 'GET',
      headers: { Accept: 'application/json' },
      signal,
    })
  } catch (error) {
    if (error?.name === 'AbortError') throw error
    throw new DashboardApiError('Could not connect to the NEXUS API.')
  }

  let payload
  try {
    payload = await response.json()
  } catch {
    throw new DashboardApiError('The NEXUS API returned invalid JSON.', {
      statusCode: response.status,
    })
  }

  if (!response.ok) {
    const body = getErrorPayload(payload)
    throw new DashboardApiError(
      getPayloadReason(payload, `NEXUS API request failed (${response.status}).`),
      { statusCode: response.status, payload: body },
    )
  }

  if (
    payload === null
    || typeof payload !== 'object'
    || Array.isArray(payload)
    || typeof payload.status !== 'string'
    || !Object.hasOwn(payload, 'data')
  ) {
    throw new DashboardApiError('The NEXUS API response did not match the expected envelope.', {
      statusCode: response.status,
    })
  }

  return payload
}

export function successfulResource(payload, updatedAt = Date.now()) {
  return {
    status: payload.status,
    payload,
    data: payload.data,
    reason: typeof payload.reason === 'string' ? payload.reason : null,
    error: null,
    updatedAt,
    failedAt: null,
    refreshing: false,
    stale: false,
  }
}

export function failedResource(previous, error, failedAt = Date.now()) {
  if (previous?.payload) {
    return {
      ...previous,
      error: error.message,
      failedAt,
      refreshing: false,
      stale: true,
    }
  }

  return {
    status: 'unavailable',
    payload: error.payload ?? null,
    data: null,
    reason: error.message,
    error: error.message,
    updatedAt: null,
    failedAt,
    refreshing: false,
    stale: false,
  }
}
