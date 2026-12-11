// Use an unguessable test topic and throwaway identities. No player data or
// gameplay address is published, even when testing an operator's public relay.
import { randomBytes } from 'node:crypto'
import { readFileSync } from 'node:fs'
import { isIP } from 'node:net'
import { parseArgs } from 'node:util'
import { pathToFileURL } from 'node:url'
import { once } from 'node:events'
import { finalizeEvent, generateSecretKey, getPublicKey, verifyEvent } from 'nostr-tools/pure'
import { v2 } from 'nostr-tools/nip44'
import WebSocket from 'ws'

const seconds = () => Math.floor(Date.now() / 1000)
const hex = n => randomBytes(n).toString('hex')

function events() {
  const host = generateSecretKey()
  const room = generateSecretKey()
  const player = generateSecretKey()
  const topic = `fray-v1:${hex(16)}:1:7:${hex(16)}`
  const offer = `fray-public-v1:${getPublicKey(room)}`
  const payload = { v: 7, session: hex(16), candidates: [], sent_at: seconds() }
  const seal = (data, key, other) => v2.encrypt(JSON.stringify({ ...payload, ...data }),
    v2.utils.getConversationKey(key, getPublicKey(other)))
  const sign = (key, kind, tags, content) => finalizeEvent({ kind, tags, content, created_at: seconds() }, key)
  return [
    sign(host, 24787, [['t', topic], ['p', getPublicKey(room)]], '1'),
    sign(player, 20910, [['t', offer]], seal({ pubkey: getPublicKey(player) }, player, room)),
    sign(room, 20911, [['p', getPublicKey(player)]],
      seal({ accepted: false, reason: 'closed', host_pubkey: getPublicKey(host) }, room, player)),
  ]
}

export async function roundtrip(url, { ca, address, timeout = 37000 } = {}) {
  const target = new URL(url)
  if (target.protocol !== 'wss:' || target.username || target.password || target.search || target.hash ||
      target.pathname !== '/fray/relay') throw Error('Expected a Fray WSS endpoint')
  const options = { ca, maxPayload: 8192, handshakeTimeout: timeout, perMessageDeflate: false }
  if (address) {
    const family = isIP(address)
    if (!family) throw Error('Expected an IP address')
    options.lookup = (_, opts, cb) => cb(null, opts.all ? [{ address, family }] : address, family)
  }
  const sockets = []
  let timer
  const failed = new Promise((_, reject) => {
    timer = setTimeout(() => reject(Error('Timed out waiting for Fray delivery')), timeout)
    for (let i = 0; i < 2; i++) {
      const socket = new WebSocket(target, options)
      sockets.push(socket)
      socket.on('error', reject)
      socket.on('close', () => reject(Error('Relay closed the test connection')))
      socket.on('message', raw => {
        try {
          const message = JSON.parse(raw)
          if (!Array.isArray(message)) throw Error('Invalid relay message')
          if (message[0] === 'CLOSED' || (message[0] === 'OK' && message[2] === false)) {
            reject(Error('Relay refused test subscription or event'))
          }
          socket.emit('frame', message)
        } catch (error) { reject(error) }
      })
    }
  })
  const wait = (socket, type, id) => new Promise(resolve => {
    function onFrame(frame) {
      if (frame[0] !== type || frame[1] !== id) return
      socket.off('frame', onFrame)
      resolve(frame[2])
    }
    socket.on('frame', onFrame)
  })
  try {
    await Promise.race([failed, Promise.all(sockets.map(socket => once(socket, 'open')))])
    for (const [i, event] of events().entries()) {
      const receiver = sockets[i % 2]
      const sender = sockets[1 - i % 2]
      const id = hex(8)
      const [tag, value] = event.tags[0]
      const ready = wait(receiver, 'EOSE', id)
      receiver.send(JSON.stringify(['REQ', id, { kinds: [event.kind], ['#' + tag]: [value] }]))
      await Promise.race([ready, failed])
      const delivered = wait(receiver, 'EVENT', id)
      sender.send(JSON.stringify(['EVENT', event]))
      const actual = await Promise.race([delivered, failed])
      if (actual?.id !== event.id || actual.sig !== event.sig || !verifyEvent(actual)) {
        throw Error(`Incorrect Fray event for kind ${event.kind}`)
      }
      receiver.send(JSON.stringify(['CLOSE', id]))
    }
  } finally {
    clearTimeout(timer)
    for (const socket of sockets) socket.terminate()
  }
}

if (import.meta.url === pathToFileURL(process.argv[1]).href) {
  try {
    const { values } = parseArgs({ options: {
      url: { type: 'string' }, 'ca-file': { type: 'string' }, 'connect-ip': { type: 'string' },
    } })
    await roundtrip(values.url, {
      ca: values['ca-file'] ? readFileSync(values['ca-file']) : undefined, address: values['connect-ip'],
    })
    console.log('Two clients received signed Fray listing, offer and answer events. Gameplay was not tested.')
  } catch (error) {
    console.error('Fray round trip failed:', error.message)
    process.exitCode = 1
  }
}
