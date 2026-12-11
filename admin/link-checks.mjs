// Run the managed node's local checks against its Link home configuration.
import { createHash, randomBytes } from 'node:crypto'
import { createSocket } from 'node:dgram'
import { lookup } from 'node:dns/promises'
import { statfs } from 'node:fs/promises'

async function profile() {
  const path = '/node/v1/info'
  const expected = await localJson(path, configuration.deskPort)
  if (!expected) return false
  const observed = await new Promise((resolve, reject) => {
    const connection = gatewayRequest({ path }, async response => {
      try {
        const chunks = []
        let length = 0
        for await (const chunk of response) {
          length += chunk.length
          if (length > 8192) throw new Error('Oversized profile')
          chunks.push(chunk)
        }
        resolve(response.statusCode === 200 && JSON.parse(Buffer.concat(chunks).toString()))
      } catch (error) { reject(error) }
    })
    connection.on('error', reject)
    connection.end()
  })
  return observed?.profile === 'kithmoot-node/1' && observed.origin === `https://${configuration.host}` &&
    typeof expected.version === 'string' && observed.version === expected.version &&
    /^[0-9a-f]{64}$/.test(expected.serviceKey) && observed.serviceKey === expected.serviceKey
}

function websocketUpgrade() {
  return new Promise((resolve, reject) => {
    const key = randomBytes(16).toString('base64')
    const expected = createHash('sha1').update(key + '258EAFA5-E914-47DA-95CA-C5AB0DC85B11').digest('base64')
    const connection = gatewayRequest({
      path: '/events',
      headers: { Upgrade: 'websocket', Connection: 'Upgrade', 'Sec-WebSocket-Key': key, 'Sec-WebSocket-Version': '13' },
    }, response => { response.resume(); resolve(false) })
    connection.on('upgrade', (response, socket) => {
      socket.destroy()
      resolve(response.statusCode === 101 && response.headers.upgrade?.toLowerCase() === 'websocket' &&
        response.headers['sec-websocket-accept'] === expected)
    })
    connection.on('error', reject)
    connection.end()
  })
}

function bindingRequest() {
  const packet = Buffer.alloc(20)
  packet.writeUInt16BE(1)
  packet.writeUInt32BE(0x2112a442, 4)
  randomBytes(12).copy(packet, 8)
  return packet
}

function validBinding(reply, packet) {
  if (reply.length < 20 || reply.length > 512 || reply.readUInt16BE(0) !== 0x101 ||
      reply.readUInt16BE(2) + 20 !== reply.length || !reply.subarray(4, 20).equals(packet.subarray(4))) return false
  let mapped = false
  for (let pos = 20; pos < reply.length;) {
    if (pos + 4 > reply.length) return false
    const type = reply.readUInt16BE(pos)
    const size = reply.readUInt16BE(pos + 2)
    pos += 4
    if (pos + size > reply.length) return false
    if (type === 0x20 && size === 8 && reply[pos] === 0 && reply[pos + 1] === 1) mapped = true
    pos += size + (4 - size % 4) % 4
    if (pos > reply.length) return false
  }
  return mapped
}

async function streamBinding(open) {
  const socket = await open(AbortSignal.timeout(2500))
  const packet = bindingRequest()
  try {
    socket.write(packet)
    let reply = Buffer.alloc(0)
    for await (const chunk of socket) {
      if (reply.length + chunk.length > 512) return false
      reply = Buffer.concat([reply, chunk])
      if (reply.length >= 20 && reply.length >= reply.readUInt16BE(2) + 20) return validBinding(reply, packet)
    }
    return false
  } finally { socket.destroy() }
}

async function udpBinding(host, port) {
  const socket = createSocket('udp4')
  const signal = AbortSignal.timeout(2500)
  const packet = bindingRequest()
  try {
    socket.connect(port, host)
    await once(socket, 'connect', { signal })
    const response = once(socket, 'message', { signal })
    socket.send(packet)
    return validBinding((await response)[0], packet)
  } finally { socket.close() }
}

async function localJson(path, port) {
  const response = await fetch(`http://127.0.0.1:${port}${path}`, { redirect: 'error', signal: AbortSignal.timeout(2500) })
  return response.ok && response.json()
}

// The edge can serve HTTPS over IPv6. TURN still needs the dedicated IPv4 route.
const roomRecords = lookup(configuration.host, { all: true }).catch(() => [])
async function localDns() {
  const turn = await lookup(`turn.${configuration.host}`, { all: true })
  const room = (await roomRecords).filter(row => row.family === 4)
  return [room, turn].every(rows => rows.length > 0 &&
    rows.every(row => row.family === 4 && row.address === configuration.relayIp))
}

async function localDnsV6() {
  // Canonicalise both sides, including expanded zero groups.
  const normal = ip => new URL(`https://[${ip}]/`).hostname
  const expected = normal(configuration.publicIpv6)
  return (await roomRecords).some(row => row.family === 6 && normal(row.address) === expected)
}

async function storageReserve() {
  const state = await statfs('/data/managed')
  return state.bavail * state.bsize >= configuration.minFreeBytes
}

const { udpTcp, tls } = configuration.turnPorts
const probes = [
  ['local-supervisor', async () => (await localJson('/node/v1/status', configuration.deskPort))?.ready === true],
  ['local-DNS', localDns],
  ...(configuration.publicIpv6 ? [['local-DNS-IPv6', localDnsV6]] : []),
  ['storage-reserve', storageReserve],
  [`STUN-UDP-${udpTcp}`, () => udpBinding(configuration.relayIp, udpTcp)],
  [`STUN-TCP-${udpTcp}`, () => streamBinding(signal => connectTcp({ host: configuration.relayIp, port: udpTcp, signal }))],
  [`STUN-TLS-${tls}`, () => streamBinding(signal => directTurnTls(configuration.relayIp, tls, signal))],
  ['link-HTTPS-profile-and-identity', profile],
  ['link-WSS-upgrade', websocketUpgrade],
  ['link-STUN-TLS', () => streamBinding(signal => linkTls(`turn.${configuration.host}`, signal, { ALPNProtocols: ['stun.turn'] }))],
]
const checks = await Promise.all(probes.map(async ([name, probe]) => ({ name, ok: await probe().catch(() => false) })))
console.log(JSON.stringify({ checks }))
