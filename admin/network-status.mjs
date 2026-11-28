import { readFile } from 'node:fs/promises'
import { request } from 'node:https'
import { getCACertificates } from 'node:tls'

const configuration = JSON.parse(await readFile('/data/managed/node.json', 'utf8'))
const certificate = await readFile(configuration.certificate, 'utf8').catch(() => null)
const tls = certificate ? { ca: [...getCACertificates(), certificate] } : {}

const endpoints = [
  ['GET', '/node/v1/info', ['v', 'profile', 'version', 'origin', 'serviceKey', 'relay', 'files', 'calls', 'existingRooms', 'turnPorts']],
  ['GET', '/node/v1/status', ['v', 'ready', 'paired', 'rooms', 'devices', 'pending', 'deleting']],
  ['GET', '/healthz', ['status', 'storage.blobs', 'storage.bytes', 'storage.reserved_bytes', 'storage.committed_bytes', 'storage.quota_bytes']],
  ['POST', '/node/v1/status', []],
  ['GET', '/v1/status', []],
  ['GET', '/v1/owner/stats', []],
  ['GET', '/api/network', []],
]

function exposedFields(payload, allowlist) {
  if (!payload || typeof payload !== 'object' || Array.isArray(payload)) return {}
  const keys = Object.keys(payload).flatMap(key => (
    key === 'storage' && payload.storage && typeof payload.storage === 'object'
      ? Object.keys(payload.storage).map(field => `storage.${field}`)
      : [key]
  ))
  return {
    fields: allowlist.filter(key => keys.includes(key)),
    otherFields: keys.filter(key => !allowlist.includes(key)).length,
  }
}

function observe([method, path, allowlist]) {
  return new Promise(resolve => {
    const target = { method, path }
    const post = method === 'POST'
    const headers = { Host: configuration.host, Connection: 'close' }
    if (post) Object.assign(headers, { 'Content-Type': 'application/json', 'Content-Length': 2 })
    // Use the local gateway namespace with the production hostname for SNI.
    // There is no DNS lookup, proxy or redirect in this request.
    const connection = request({
      host: '127.0.0.1', port: 443, servername: configuration.host, path, method,
      headers, agent: false, signal: AbortSignal.timeout(2500), ...tls,
    }, response => {
      let body = ''
      response.setEncoding('utf8')
      response.on('data', chunk => {
        body += chunk
        if (body.length > 8192) connection.destroy(new Error('Oversized response'))
      })
      response.on('error', () => resolve(target))
      response.on('end', () => {
        const answer = { ...target, status: response.statusCode }
        const server = response.headers.server
        if (typeof server === 'string' && /^nginx(?:\/[0-9.]+)?$/.test(server)) answer.server = server
        // The audit carries schema and status only. Response values stay local.
        if (response.statusCode === 200 && response.headers['content-type']?.startsWith('application/json')) {
          try { Object.assign(answer, exposedFields(JSON.parse(body), allowlist)) } catch { /* Unrecognised response. */ }
        }
        resolve(answer)
      })
    })
    connection.on('error', () => resolve(target))
    connection.end(post ? '{}' : undefined)
  })
}

async function routes(file, readRoute) {
  try {
    const lines = (await readFile(file, 'utf8')).trim().split('\n')
    return [...new Set(lines.map(line => readRoute(line.trim().split(/\s+/))).filter(Boolean))]
  } catch (error) {
    if (error.code === 'ENOENT') return []
    return null
  }
}

const [ipv4, ipv6, surface] = await Promise.all([
  routes('/proc/net/route', ([device, address, , flags, , , , mask]) => (
    address === '00000000' && mask === '00000000' && (Number.parseInt(flags, 16) & 1) ? device : null
  )),
  routes('/proc/net/ipv6_route', ([address, prefix, , sourcePrefix, , , , , flags, device]) => (
    prefix === '00' && sourcePrefix === '00' && /^0+$/.test(address) &&
      device !== 'lo' && (Number.parseInt(flags, 16) & 1) ? device : null
  )),
  Promise.all(endpoints.map(observe)),
])

console.log(JSON.stringify({ hostname: configuration.host, ipv4, ipv6, surface }))
