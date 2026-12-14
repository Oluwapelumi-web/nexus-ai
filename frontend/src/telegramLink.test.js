import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import test from 'node:test'

test('dashboard exposes an accessible Telegram link with the configured bot URL', async () => {
  const app = await readFile(new URL('./App.jsx', import.meta.url), 'utf8')
  assert.match(app, /href="https:\/\/t\.me\/NEXUS095_AI_bot"/)
  assert.match(app, /aria-label="Open the NEXUS AI Telegram bot"/)
  assert.match(app, /target="_blank" rel="noopener noreferrer"/)
  assert.match(app, /Open Telegram bot/)
})
