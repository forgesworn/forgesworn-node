import { execFileSync } from 'node:child_process'
import { existsSync, mkdtempSync, readFileSync, rmdirSync, unlinkSync, writeFileSync } from 'node:fs'
import { isDeepStrictEqual } from 'node:util'

const env = process.env
const state = '/data/managed'
const release = '/opt/kithmoot-node'
const [first, last] = (env.SPRY_RELAY_PORTS ?? '').split(':').map(Number)
const configuration = {
  v: 1,
  host: env.PUBLIC_HOST,
  hosting: 'rented',
  relayIp: env.PUBLIC_IP,
  aggregateBytesPerSecond: Number(env.AGGREGATE_BYTES_PER_SECOND),
  maxBytes: Number(env.ROOM_STORAGE_BYTES),
  minFreeBytes: Number(env.ROOM_MIN_FREE_BYTES),
  maxRooms: Number(env.ROOM_MAX_ROOMS),
  origins: (env.ALLOWED_ORIGINS ?? '').split(',').map(origin => origin.trim()).filter(Boolean),
  spryBinary: `${release}/bin/spry-node`,
  shelterBinary: `${release}/bin/wok-roomd`,
  certificate: '/run/secrets/turn_fullchain',
  certificateKey: '/run/secrets/turn_privkey',
  turnPorts: { udpTcp: Number(env.SPRY_TURN_PORT), tls: Number(env.SPRY_TLS_PORT) },
  relayPortFirst: first,
  relayPortCount: last - first + 1,
  deskPort: 3745,
  spryPort: 3744,
  shelterPort: 7447,
}

const stored = `${state}/node.json`
const interrupted = existsSync(`${state}/initialising`)
if (interrupted || !existsSync(stored)) {
  const directory = mkdtempSync('/tmp/kithmoot-config-')
  const path = `${directory}/node.json`
  try {
    writeFileSync(path, JSON.stringify(configuration), { mode: 0o600 })
    execFileSync(`${release}/kithmoot-node`, [interrupted ? 'resume-init' : 'init',
      '--state', state, '--configuration', path], { stdio: 'inherit' })
  } finally {
    if (existsSync(path)) unlinkSync(path)
    rmdirSync(directory)
  }
} else if (!isDeepStrictEqual(configuration, JSON.parse(readFileSync(stored, 'utf8')))) {
  throw new Error('Managed room configuration differs from the initialised node. Restore the established settings before starting it.')
}
