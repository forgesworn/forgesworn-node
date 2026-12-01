const missing = 'Unavailable'
const interfaces = names => Array.isArray(names) ? names.join(', ') || 'No default route found' : missing
const configured = value => value === true ? 'Configured' : value === false ? 'Off' : missing

const scopes = {
  loopback: 'Loopback only',
  'non-loopback': 'Includes non-loopback addresses',
  host: 'Host network',
  unpublished: 'No published bindings found',
}

const labels = {
  v: 'API version',
  profile: 'Node profile',
  version: 'Software version',
  origin: 'Node origin',
  serviceKey: 'Node public key',
  relay: 'Relay address',
  files: 'File feature state',
  calls: 'Call mode',
  existingRooms: 'Existing-room support',
  turnPorts: 'TURN ports',
  ready: 'Readiness',
  paired: 'Owner pairing state',
  rooms: 'Room count',
  devices: 'Device count',
  pending: 'Pending-operation count',
  deleting: 'Deletion state',
  status: 'Health status',
  'storage.blobs': 'Blob count',
  'storage.bytes': 'Stored bytes',
  'storage.reserved_bytes': 'Reserved bytes',
  'storage.committed_bytes': 'Committed bytes',
  'storage.quota_bytes': 'Storage quota',
}

function route(device, tunnels) {
  if (device === '') return 'No route found'
  if (!device) return missing
  if (tunnels[device]) return `${tunnels[device]} (${device})`
  if (/^(utun|tun|tap|wg|tailscale|ppp)[0-9]/.test(device)) return `${device} (tunnel interface)`
  return device
}

function hostRoutes(host) {
  if (!Array.isArray(host?.ipv4)) return missing
  const [first, second] = host.ipv4.map(device => route(device, host.tunnels))
  return first === second ? `${first} · 2 samples` : `${first} / ${second}`
}

function logCap(log) {
  if (!log?.driver) return missing
  if (log.driver === 'none') return 'Off'
  return log.size && log.files ? `${log.driver} · ${log.size} × ${log.files}` : `${log.driver} · cap unspecified`
}

function responseDetails(response) {
  if (response.status === undefined) return 'Gateway probe unavailable'
  if (response.status === 401 || response.status === 403) return 'Unsigned request refused'
  if (response.status === 404) return 'Route closed'
  const fields = (response.fields ?? []).map(key => labels[key]).filter(Boolean)
  if (response.otherFields) fields.push(`${response.otherFields} additional field(s)`)
  return fields.join(', ') || 'HTTP status observed'
}

export function linkRows(link) {
  return [
    ['Paired edge', link ? (link.peerConnected ? 'Connected' : 'Disconnected') : missing],
    // Adapters older than these fields do not report them.
    ['Failed attempts to reach the edge since start', link?.connectFailures],
    ['Reason for the latest failed attempt', link?.connectFailures === undefined ? undefined
      : link.lastConnectFailure ?? 'None'],
    ['Home streams in use / cap', link ? `${link.activeStreams} / ${link.maxStreams}` : missing],
    ['Refused at home cap since start', link?.refusedCapacity],
    ['Gateway connections failed since start', link?.setupFailures],
    ['Refused at edge', 'Available on the edge adapter'],
  ]
}

export function renderNetwork(report, element) {
  const { host, tor, node, wildbloom, gateway, bindings, scope, logs } = report
  const server = node?.surface.find(response => response.server)?.server
  const groups = [
    ['Host VPN and DNS', [
      ['IPv4 route lookups', hostRoutes(host)],
      ['IPv6 route lookup', route(host?.ipv6, host?.tunnels ?? {})],
      ['Default DNS interface', route(host?.resolverInterface, host?.tunnels ?? {})],
      ['Connected VPN interfaces', Object.keys(host?.tunnels ?? {}).map(device => route(device, host.tunnels)).join(', ') || missing],
      ['Docker Internet egress', 'Unmeasured'],
      ['Client DNS and WebRTC paths', 'Unmeasured'],
    ]],
    ['Tor', [
      ['Host Tor process', tor?.running === true ? 'Running' : tor?.running === false ? 'Stopped' : missing],
      ['Tor executable', tor?.installed ? 'On PATH' : 'Unavailable on PATH'],
      ['Host SOCKS handshake', tor?.socksPorts.length ? tor.socksPorts.join(', ') : 'No verified standard listener'],
      ['Tor circuit / bootstrap', 'Unmeasured'],
      ['Wildbloom managed Tor', configured(wildbloom?.managedTor)],
      ['Wildbloom mirror SOCKS proxy', configured(wildbloom?.mirrorProxy)],
    ]],
    ['NAT and reachability', [
      ['Node network driver', report.networkDriver],
      ['Published host scope', scopes[scope]],
      ['IPv4 default route in node namespace', interfaces(node?.ipv4)],
      ['IPv6 default route in node namespace', interfaces(node?.ipv6)],
      ['Upstream NAT mapping and filtering', 'Unmeasured'],
      ['Off-network reachability', 'Unmeasured'],
    ]],
  ]

  if (Object.hasOwn(report, 'linkHome')) groups.unshift(['Link home adapter', linkRows(report.linkHome)])
  const panels = groups.map(([title, rows]) => panel(title, rows, element))
  document.getElementById('network-fields').replaceChildren(...panels)
  const scopeNote = {
    loopback: 'The node’s published ports are bound to the Docker host’s loopback interface.',
    'non-loopback': 'Some ports bind off loopback. Reachability depends on the host firewall and upstream network.',
    host: 'In host network mode, listener and firewall rules determine who can reach the gateway.',
    unpublished: 'Docker reports no published ports for this node.',
  }
  document.getElementById('exposure-scope').textContent = scopeNote[scope]
  document.getElementById('exposure-note').textContent = [
    Object.hasOwn(report, 'linkHome') ? 'Local probe via 127.0.0.1:9445 with a loopback PROXY header and the room TLS hostname.'
      : node?.surface?.length ? 'Requests use the node namespace’s HTTPS gateway without a signer.' : 'Gateway checks unavailable.',
    server ? `The Server header discloses ${server}.` : '',
  ].filter(Boolean).join(' ')
  document.getElementById('exposure-rows').replaceChildren(...(node?.surface ?? []).map(response => {
    const row = element('tr')
    const path = element('th', undefined, 'data')
    path.scope = 'row'
    path.append(element('code', `${response.method} ${response.path}`))
    row.append(path, element('td', response.status ?? 'Unavailable', 'data'), element('td', responseDetails(response), 'exposure-details'))
    return row
  }))
  document.getElementById('exposure-table').hidden = !node?.surface?.length
  document.getElementById('binding-list').replaceChildren(...bindings.map(binding => {
    const address = binding.address.includes(':') ? `[${binding.address}]` : binding.address
    return element('li', `${address}:${binding.port}/${binding.target.split('/')[1]}`)
  }))
  document.getElementById('network-logs').replaceChildren(panel('Logging configuration', [
    ['Gateway access logs', gateway?.accessLogs === 'default' ? 'Nginx default' : gateway?.accessLogs ?? missing],
    ['Gateway error levels', gateway?.errorLevels.join(', ') || missing],
    ['Forwards peer address upstream', gateway?.forwardsPeerAddress === true ? 'Yes' : gateway?.forwardsPeerAddress === false ? 'No' : missing],
    ['Managed rooms log driver', logCap(logs.spry)],
    ['Wildbloom log driver', logCap(logs.wildbloom)],
    ['Gateway log driver', logCap(logs.gateway)],
  ], element))
}

function panel(title, rows, element) {
  const section = element('section', undefined, 'panel detail-panel')
  const list = element('dl')
  for (const [label, value] of rows) {
    list.append(element('dt', label), element('dd', value ?? missing))
  }
  section.append(element('h3', title), list)
  return section
}
