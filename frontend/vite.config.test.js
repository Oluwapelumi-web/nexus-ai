import assert from 'node:assert/strict'
import { EventEmitter } from 'node:events'
import { test } from 'node:test'
import {
  installCodespacesOriginRestoration,
  publicCodespacesOrigin,
  restoredCodespacesOrigin,
  default as viteConfig,
} from './vite.config.js'

const environment = {
  CODESPACE_NAME: 'expert-disco-pjj47pwxjjjvc96gj',
  GITHUB_CODESPACES_PORT_FORWARDING_DOMAIN: 'app.github.dev',
}
const publicOrigin = 'https://expert-disco-pjj47pwxjjjvc96gj-5173.app.github.dev'

function proxyHeaders(overrides = {}) {
  return {
    origin: 'http://localhost:5173',
    referer: `${publicOrigin}/`,
    'sec-fetch-site': 'same-origin',
    ...overrides,
  }
}

function runProxyHook(headers, env = environment, { method = 'POST', url = '/api/auth/enroll' } = {}) {
  const proxy = new EventEmitter()
  installCodespacesOriginRestoration(proxy, env)
  const writtenHeaders = []
  proxy.emit('proxyReq', {
    setHeader: (name, value) => writtenHeaders.push([name, value]),
  }, { headers, method, url })
  return writtenHeaders
}

test('restores the exact public origin for a same-origin Codespaces enrollment request', () => {
  assert.equal(publicCodespacesOrigin(environment), publicOrigin)
  assert.equal(restoredCodespacesOrigin(proxyHeaders(), environment), publicOrigin)
  assert.deepEqual(runProxyHook(proxyHeaders()), [['origin', publicOrigin]])
})

test('does not restore the origin for an unrelated Referer', () => {
  const headers = proxyHeaders({ referer: 'https://attacker.example/' })
  assert.equal(restoredCodespacesOrigin(headers, environment), null)
  assert.deepEqual(runProxyHook(headers), [])
})

test('does not restore the origin when Referer is missing or malformed', () => {
  assert.equal(restoredCodespacesOrigin(proxyHeaders({ referer: undefined }), environment), null)
  assert.equal(restoredCodespacesOrigin(proxyHeaders({ referer: 'not a URL' }), environment), null)
  assert.deepEqual(runProxyHook(proxyHeaders({ referer: undefined })), [])
})

test('does not restore the origin for cross-site or missing Fetch Metadata', () => {
  for (const site of ['cross-site', 'same-site', undefined]) {
    const headers = proxyHeaders({ 'sec-fetch-site': site })
    assert.equal(restoredCodespacesOrigin(headers, environment), null)
    assert.deepEqual(runProxyHook(headers), [])
  }
})

test('does not rewrite a request carrying localhost Referer or an already-public Origin', () => {
  assert.deepEqual(runProxyHook(proxyHeaders({ referer: 'http://localhost:5173/' })), [])
  assert.deepEqual(runProxyHook(proxyHeaders({ origin: publicOrigin })), [])
})

test('normal local development keeps its original localhost Origin', () => {
  const localHeaders = {
    origin: 'http://localhost:5173',
    referer: 'http://localhost:5173/',
    'sec-fetch-site': 'same-origin',
  }
  assert.equal(publicCodespacesOrigin({}), null)
  assert.equal(restoredCodespacesOrigin(localHeaders, {}), null)
  assert.deepEqual(runProxyHook(localHeaders, {}), [])
})

test('the shared /api proxy restores Origin on owner and customer POST routes', () => {
  const proxy = viteConfig.server.proxy
  assert.equal(proxy['/api'].target, 'http://127.0.0.1:8000')
  const postRoutes = [
    '/api/auth/enroll',
    '/api/owner/intelligence-cycle',
    '/api/owner/paper-cycle',
    '/api/customer/register',
    '/api/customer/login',
    '/api/customer/logout',
    '/api/customer/portfolio/starting-balance',
    '/api/customer/paper-cycle',
    '/api/customer/intelligence-cycle',
    '/api/customer/paper-order',
  ]
  for (const url of postRoutes) {
    assert.deepEqual(
      runProxyHook(proxyHeaders(), environment, { method: 'POST', url }),
      [['origin', publicOrigin]],
      url,
    )
  }
})

test('session restoration GET and non-API requests keep their original Origin', () => {
  assert.deepEqual(runProxyHook(proxyHeaders(), environment, {
    method: 'GET', url: '/api/auth/session',
  }), [])
  assert.deepEqual(runProxyHook(proxyHeaders(), environment, {
    method: 'POST', url: '/unrelated/action',
  }), [])
})

test('valid Codespaces origin metadata is required and malformed origins fail closed', () => {
  for (const env of [
    {},
    { ...environment, CODESPACE_NAME: 'bad_name' },
    { ...environment, GITHUB_CODESPACES_PORT_FORWARDING_DOMAIN: 'attacker.example/path' },
  ]) {
    assert.deepEqual(runProxyHook(proxyHeaders(), env), [])
  }
  assert.deepEqual(runProxyHook(proxyHeaders({
    referer: `https://user@${publicOrigin.slice('https://'.length)}/`,
  })), [])
})
