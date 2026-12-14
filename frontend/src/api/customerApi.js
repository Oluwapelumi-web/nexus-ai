export class CustomerApiError extends Error {
  constructor(message, statusCode = null) {
    super(message)
    this.name = 'CustomerApiError'
    this.statusCode = statusCode
  }
}

async function request(path, { method = 'GET', body, csrfToken, idempotencyKey, fetchImpl = globalThis.fetch } = {}) {
  let response
  try {
    response = await fetchImpl(path, {
      method,
      credentials: 'same-origin',
      headers: {
        Accept: 'application/json',
        ...(body ? { 'Content-Type': 'application/json' } : {}),
        ...(csrfToken ? { 'X-CSRF-Token': csrfToken } : {}),
        ...(idempotencyKey ? { 'Idempotency-Key': idempotencyKey } : {}),
      },
      ...(body ? { body: JSON.stringify(body) } : {}),
    })
  } catch {
    throw new CustomerApiError('Could not connect to customer account services.')
  }
  if (response.status === 204) return null
  let payload
  try {
    payload = await response.json()
  } catch {
    throw new CustomerApiError('Customer account service returned an invalid response.', response.status)
  }
  if (!response.ok) {
    throw new CustomerApiError(
      typeof payload?.detail === 'string' ? payload.detail : 'Customer request was rejected.',
      response.status,
    )
  }
  return payload
}

export const getCustomerSession = (options) => request('/api/customer/session', options)
export const registerCustomer = (email, password, startingBalance, options) => request('/api/customer/register', {
  ...options, method: 'POST', body: { email, password, starting_balance_usd: startingBalance },
})
export const loginCustomer = (email, password, options) => request('/api/customer/login', {
  ...options, method: 'POST', body: { email, password },
})
export const logoutCustomer = (csrfToken, options) => request('/api/customer/logout', {
  ...options, method: 'POST', csrfToken,
})
export const getCustomerPortfolio = (options) => request('/api/customer/portfolio', options)
export const getCustomerPaperCycle = (options) => request('/api/customer/paper-cycle', options)
export const getCustomerDiscovery = (options) => request('/api/customer/discovery', options)
export const runCustomerIntelligenceCycle = (csrfToken, idempotencyKey, options) => request('/api/customer/intelligence-cycle', {
  ...options, method: 'POST', csrfToken, idempotencyKey,
})
export const runCustomerPaperCycle = (csrfToken, idempotencyKey, options) => request('/api/customer/paper-cycle', {
  ...options, method: 'POST', csrfToken, idempotencyKey,
})
export const runCustomerPaperOrder = (csrfToken, tokenAddress, idempotencyKey, options) => request('/api/customer/paper-order', {
  ...options, method: 'POST', csrfToken, idempotencyKey,
  body: { token_address: tokenAddress },
})
export const setCustomerStartingBalance = (csrfToken, startingBalance, options) => request('/api/customer/portfolio/starting-balance', {
  ...options, method: 'POST', csrfToken, body: { starting_balance_usd: startingBalance },
})
