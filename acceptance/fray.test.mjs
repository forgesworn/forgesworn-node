import { test } from 'node:test'
import assert from 'node:assert/strict'
import { once } from 'node:events'
import { execFileSync } from 'node:child_process'
import { createServer } from 'node:https'
import { mkdtempSync, readFileSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { WebSocketServer } from 'ws'
import { verifyEvent } from 'nostr-tools/pure'
import { roundtrip } from './fray.mjs'

test('Fray delivery requires both peers and all three signed events over trusted TLS', async t => {
  const dir = mkdtempSync(join(tmpdir(), 'fray-roundtrip-'))
  t.after(() => rmSync(dir, { recursive: true, force: true }))
  execFileSync('openssl', ['req', '-x509', '-newkey', 'rsa:2048', '-days', '1', '-nodes',
    '-subj', '/CN=relay.test', '-addext', 'subjectAltName=DNS:relay.test', '-keyout', 'key', '-out', 'cert'],
  { cwd: dir, stdio: 'ignore' })
  const ca = readFileSync(join(dir, 'cert'))
  const server = createServer({ cert: ca, key: readFileSync(join(dir, 'key')) })
  const relay = new WebSocketServer({ server, path: '/fray/relay' })
  t.after(() => { relay.close(); server.close() })
  server.listen(0, '127.0.0.1')
  await once(server, 'listening')
  const url = `wss://relay.test:${server.address().port}/fray/relay`
  const options = { address: '127.0.0.1', ca }
  const kinds = []
  let mode = 'ok'
  relay.on('connection', client => {
    client.on('message', raw => {
      const [verb, value, filter] = JSON.parse(raw)
      if (verb === 'REQ') {
        client.subscription = { value, filter }
        client.send(JSON.stringify(['EOSE', value]))
      } else if (verb === 'CLOSE') client.subscription = null
      else if (verb === 'EVENT') {
        assert.ok(verifyEvent(value))
        kinds.push(value.kind)
        const [key, tag] = value.tags[0]
        for (const peer of relay.clients) {
          if (client === peer || !peer.subscription) continue
          const { filter, value: id } = peer.subscription
          if (filter.kinds[0] !== value.kind || filter['#' + key][0] !== tag) continue
          if (mode === 'drop') continue
          if (mode === 'wrong') value.content += 'x'
          peer.send(JSON.stringify(['EVENT', id, value]))
        }
      }
    })
  })
  await roundtrip(url, options)
  assert.deepEqual(kinds, [24787, 20910, 20911])
  mode = 'wrong'
  await assert.rejects(roundtrip(url, options), /Incorrect/)
  mode = 'drop'
  await assert.rejects(roundtrip(url, { ...options, timeout: 750 }), /Timed out/)
  await assert.rejects(roundtrip(url.replace('relay.test', 'other.test'), options), /does not match/)
})
