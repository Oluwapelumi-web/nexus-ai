import react from '@vitejs/plugin-react'
import process from 'node:process'
import { defineConfig } from 'vite'

const rewrittenCodespacesOrigin = 'http://localhost:5173'
const codespaceLabelPattern = /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/
const forwardingDomainPattern = /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$/

export function publicCodespacesOrigin(environment = process.env) {
  const name = environment.CODESPACE_NAME?.trim().toLowerCase() ?? ''
  const domain = environment.GITHUB_CODESPACES_PORT_FORWARDING_DOMAIN
    ?.trim().toLowerCase().replace(/^\.+|\.+$/g, '') ?? ''
  if (!codespaceLabelPattern.test(name) || !forwardingDomainPattern.test(domain)) return null
  return `https://${name}-5173.${domain}`
}

export function restoredCodespacesOrigin(headers, environment = process.env) {
  const trustedOrigin = publicCodespacesOrigin(environment)
  if (!trustedOrigin || headers.origin !== rewrittenCodespacesOrigin) return null
  if (headers['sec-fetch-site'] !== 'same-origin') return null

  const referer = headers.referer
  if (typeof referer !== 'string') return null
  try {
    const refererUrl = new URL(referer)
    if (refererUrl.origin !== trustedOrigin || refererUrl.username || refererUrl.password) return null
  } catch {
    return null
  }
  return trustedOrigin
}

export function installCodespacesOriginRestoration(proxy, environment = process.env) {
  proxy.on('proxyReq', (proxyRequest, incomingRequest) => {
    // Only browser form/action submissions need Origin validation. Keep GET
    // requests (including session restoration) unchanged, and constrain this
    // handler to the API proxy even if it is reused elsewhere later.
    if (incomingRequest.method !== 'POST' || !incomingRequest.url?.startsWith('/api/')) return
    const restoredOrigin = restoredCodespacesOrigin(incomingRequest.headers, environment)
    if (restoredOrigin) proxyRequest.setHeader('origin', restoredOrigin)
  })
}

export default defineConfig({
  plugins: [react()],
  server: {
    host: '0.0.0.0',
    proxy: {
      '/api': {
        target: 'http://127.0.0.1:8000',
        configure: (proxy) => installCodespacesOriginRestoration(proxy),
      },
      '/ws': {
        target: 'ws://127.0.0.1:8000',
        ws: true,
      },
    },
  },
})
