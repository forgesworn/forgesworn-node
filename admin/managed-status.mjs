import { readFile, statfs } from 'node:fs/promises'
import { connect } from 'node:net'

const state = '/data/managed'
const configuration = JSON.parse(await readFile(`${state}/node.json`, 'utf8'))
const number = value => Number.isSafeInteger(value) && value >= 0 ? value : null
const flag = value => typeof value === 'boolean' ? value : null

function statusSocket(name, request) {
  return new Promise((resolve, reject) => {
    const socket = connect(`${state}/${name}.sock`, () => socket.end(JSON.stringify(request)))
    let text = ''
    socket.setTimeout(2500, () => socket.destroy(new Error('Status timed out')))
    socket.setEncoding('utf8')
    socket.on('error', reject)
    socket.on('data', chunk => {
      text += chunk
      if (text.length > 65536) socket.destroy(new Error('Status reply is too large'))
    })
    socket.on('end', () => {
      try {
        const answer = JSON.parse(text)
        if (answer.ok !== true) throw new Error('Status unavailable')
        resolve(answer.result)
      } catch (error) {
        reject(error)
      }
    })
  })
}

async function spryStatus() {
  const response = await fetch(`http://127.0.0.1:${configuration.spryPort}/v1/status`, {
    redirect: 'error',
    signal: AbortSignal.timeout(2500),
  })
  if (!response.ok) throw new Error('Spry status unavailable')
  return response.json()
}

async function openConnections(port) {
  const files = await Promise.all([
    readFile('/proc/net/tcp', 'utf8'),
    readFile('/proc/net/tcp6', 'utf8').catch(() => ''),
  ])
  return files.flatMap(file => file.trim().split('\n').slice(1)).filter(row => {
    const [, local, , connectionState] = row.trim().split(/\s+/)
    return connectionState === '01' && Number.parseInt(local.split(':').at(-1), 16) === port
  }).length
}

async function volumeFreeBytes() {
  const filesystem = await statfs(state)
  return number(filesystem.bavail * filesystem.bsize)
}

const [node, relay, turn, info, relayConnections, freeBytes, release] = (await Promise.allSettled([
  statusSocket('node', { op: 'status' }),
  statusSocket('shelter', { v: 1, op: 'status' }),
  spryStatus(),
  statusSocket('node', { op: 'info' }),
  openConnections(configuration.shelterPort),
  volumeFreeBytes(),
  readFile('/opt/kithmoot-node/release.json', 'utf8').then(JSON.parse),
])).map(result => result.status === 'fulfilled' ? result.value : null)
const revisions = Object.fromEntries((release?.dependencies ?? []).map(({ name, revision }) => [name, revision]))

// Only aggregate operator data leaves the container.
console.log(JSON.stringify({
  host: configuration.host,
  node: node && {
    ready: flag(node.ready), paired: flag(node.paired), rooms: number(node.rooms),
    devices: number(node.devices), pending: number(node.pending), roomLimit: number(configuration.maxRooms),
    version: info?.version ?? release?.version ?? null, controlPort: number(configuration.deskPort),
    freeBytes, minFreeBytes: number(configuration.minFreeBytes),
  },
  spry: turn && {
    ready: flag(turn.ready), leaseActive: flag(turn.leaseActive), allocations: number(turn.allocations),
    capacity: number(configuration.relayPortCount), forwardedBytes: number(turn.forwardedBytes),
    revision: revisions.spry ?? null, rateLimit: number(configuration.aggregateBytesPerSecond),
    relayPortFirst: number(configuration.relayPortFirst),
    udpTcpPort: number(configuration.turnPorts?.udpTcp),
    tlsPort: number(configuration.turnPorts?.tls), statusPort: number(configuration.spryPort),
  },
  wok: relay && {
    leaseActive: flag(relay.leaseActive), rooms: number(relay.rooms), devices: number(relay.devices),
    usedBytes: number(relay.usedBytes), maxBytes: number(configuration.maxBytes),
    openConnections: relayConnections, revision: revisions.shelter ?? null, listenPort: number(configuration.shelterPort),
    freeBytes, minFreeBytes: number(configuration.minFreeBytes),
  },
}))
