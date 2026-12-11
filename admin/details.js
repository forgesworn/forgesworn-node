const percent = (value, limit) => Number.isFinite(value) && limit > 0
  ? `${(100 * value / limit).toFixed(1)}%` : null

const state = value => value === true ? 'Enabled' : value === false ? 'Disabled' : null
const port = value => value > 0 ? String(value) : null
const localPort = port => port > 0 ? `127.0.0.1:${port}` : null

export function fields({ count, bytes, lease }) {
  return {
    node: {
      title: 'Room manager',
      description: 'KithMoot room lifecycle, device access and supervisor state.',
      container: 'spry',
      checks: ['local-supervisor', 'storage-reserve', 'local-DNS', 'local-DNS-IPv6'],
      groups: [
        ['Rooms and access', [
          ['Owner pairing', m => m.paired === true ? 'Paired' : m.paired === false ? 'Unpaired' : null],
          ['Rooms held', m => count(m.rooms)],
          ['Room limit', m => count(m.roomLimit)],
          ['Granted devices', m => count(m.devices)],
          ['Pending operations', m => count(m.pending)],
        ]],
        ['Supervisor', [
          ['Version', m => m.version],
          ['Local API listener', m => localPort(m.controlPort)],
          ['Available on state filesystem', m => bytes(m.freeBytes)],
          ['Minimum free space', m => bytes(m.minFreeBytes)],
        ]],
      ],
    },
    spry: {
      title: 'Spry',
      description: 'STUN address discovery and TURN media relay.',
      container: 'spry',
      checks: ['STUN-', 'link-STUN-TLS'],
      groups: [
        ['Relay usage', [
          ['Active allocations', m => count(m.allocations)],
          ['Allocation capacity', m => count(m.capacity)],
          ['Capacity in use', m => percent(m.allocations, m.capacity)],
          ['Forwarded since start', m => bytes(m.forwardedBytes)],
          ['Supervisor lease', m => lease(m.leaseActive)],
        ]],
        ['Transport settings', [
          ['UDP / TCP port', m => port(m.udpTcpPort)],
          ['Direct TLS port', m => port(m.tlsPort)],
          ['TLS via gateway', (_m, data) => data.host && `turn.${data.host}:443`],
          ['UDP relay port range', m => m.relayPortFirst && m.capacity
            ? `${m.relayPortFirst}–${m.relayPortFirst + m.capacity - 1}` : null],
          ['Aggregate forwarding ceiling', m => m.rateLimit > 0 ? `${bytes(m.rateLimit)}/s` : null],
          ['Local status listener', m => localPort(m.statusPort)],
          ['Bundled image digest', m => m.revision],
        ]],
      ],
    },
    wok: {
      title: 'Wok',
      description: 'Private event storage and relay connections for managed rooms.',
      container: 'spry',
      checks: ['WSS-authentication-challenge', 'link-WSS-upgrade', 'storage-reserve'],
      groups: [
        ['Relay activity', [
          ['Synced rooms', m => count(m.rooms)],
          ['Relay grants', m => count(m.devices)],
          ['Established relay TCP connections', m => count(m.openConnections)],
          ['Supervisor lease', m => lease(m.leaseActive)],
        ]],
        ['Storage and listener', [
          ['Logical event storage', m => bytes(m.usedBytes)],
          ['Room storage limit', m => bytes(m.maxBytes)],
          ['Capacity in use', m => percent(m.usedBytes, m.maxBytes)],
          ['Available on state filesystem', m => bytes(m.freeBytes)],
          ['Minimum free space', m => bytes(m.minFreeBytes)],
          ['Local relay listener', m => localPort(m.listenPort)],
          ['WebSocket endpoint', (_m, data) => data.host && `wss://${data.host}/events`],
          ['Bundled source revision', m => m.revision],
        ]],
      ],
    },
    wildbloom: {
      title: 'Wildbloom',
      description: 'Blob storage and upload capacity.',
      container: 'wildbloom',
      groups: [
        ['Storage accounting', [
          ['Stored blobs', m => count(m.blobs)],
          ['Stored payload', m => bytes(m.bytes)],
          ['Reserved for uploads', m => bytes(m.reservedBytes)],
          ['Committed storage', m => bytes(m.committedBytes)],
          ['Storage quota', m => bytes(m.quotaBytes)],
          ['Quota committed', m => percent(m.committedBytes, m.quotaBytes)],
          ['Available on data filesystem', m => bytes(m.freeBytes)],
        ]],
        ['Upload settings', [
          ['Maximum blob size', m => bytes(m.maxBlobBytes)],
          ['Direct HTTPS mirrors', m => state(m.directMirrors)],
          ['Storage proofs', m => state(m.storageProofs)],
          ['Health endpoint', (_m, data) => Object.hasOwn(data, 'linkHome') ? 'Private to this node' : data.host && `https://${data.host}/healthz`],
        ]],
      ],
    },
    gateway: {
      title: 'Gateway',
      description: 'HTTPS, WebSocket and TURN-over-TLS routing.',
      container: 'gateway',
      checks: ['HTTPS-profile-and-identity', 'WSS-authentication-challenge', 'STUN-TLS-443', 'local-DNS', 'local-DNS-IPv6',
        'link-HTTPS-profile-and-identity', 'link-WSS-upgrade', 'link-STUN-TLS'],
      groups: [
        ['Installed HTTPS certificate', [
          ['Subject', m => m.subject],
          ['Issuer', m => m.issuer],
          ['Expires', m => m.expiresAt && new Date(m.expiresAt).toLocaleString()],
        ]],
        ['Routes', [
          ['Managed room API', (_m, data) => data.host && `https://${data.host}/node/v1/info`],
          ['Private relay', (_m, data) => data.host && `wss://${data.host}/events`],
          ['Blob storage health', (_m, data) => Object.hasOwn(data, 'linkHome') ? 'Closed at the Link gateway' : data.host && `https://${data.host}/healthz`],
          ['TURN TLS hostname', (_m, data) => data.host && `turn.${data.host}`],
        ]],
      ],
    },
  }
}

export function checkLabel(name) {
  const labels = {
    'link-HTTPS-profile-and-identity': 'Loopback Link gateway serves the expected HTTPS profile and identity',
    'link-WSS-upgrade': 'Loopback Link gateway upgrades the secure Wok WebSocket',
    'link-STUN-TLS': 'Loopback Link gateway returns a TURN/TLS STUN binding reply',
    'local-supervisor': 'Local supervisor readiness',
    'storage-reserve': 'Required free disk space',
    'local-DNS': 'Local DNS matches the configured IPv4 for the room and TURN',
    'local-DNS-IPv6': 'Local DNS includes the configured room frontend IPv6',
    'HTTPS-profile-and-identity': 'HTTPS serves the expected node profile and identity',
    'WSS-authentication-challenge': 'Secure WebSocket presents an authentication challenge',
  }
  const transport = /^STUN-(UDP|TCP|TLS)-([0-9]+)$/.exec(name)
  return transport ? `STUN binding over ${transport[1]} on port ${transport[2]}` : labels[name]
}
