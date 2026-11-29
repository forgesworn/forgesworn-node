import { checkLabel, fields } from './details.js'
import { linkRows, renderNetwork } from './network.js'

const byId = id => document.getElementById(id)
const summary = byId('summary')
const checked = byId('checked')
const refreshButton = byId('refresh')
const dialog = byId('restart-dialog')
const detailRestart = byId('detail-restart')
const runChecks = byId('run-checks')
const numberFormat = new Intl.NumberFormat(undefined, { maximumFractionDigits: 1 })
const missing = '—'

function count(value) {
  return Number.isFinite(value) ? numberFormat.format(value) : missing
}

function bytes(value) {
  if (!Number.isFinite(value)) return missing
  const units = ['B', 'KiB', 'MiB', 'GiB', 'TiB', 'PiB']
  let unit = 0
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024
    unit += 1
  }
  return `${numberFormat.format(value)} ${units[unit]}`
}

function usage(value, limit, format) {
  return Number.isFinite(value) && Number.isFinite(limit)
    ? `${format(value)} / ${format(limit)}`
    : format(value)
}

function lease(value) {
  if (value === true) return 'Active'
  if (value === false) return 'Expired'
  return missing
}

function uptime(date) {
  const elapsed = Date.now() - Date.parse(date)
  if (!Number.isFinite(elapsed) || Date.parse(date) < 0) return missing
  const minutes = Math.max(0, Math.floor(elapsed / 60_000))
  const hours = Math.floor(minutes / 60)
  if (hours >= 24) return `${Math.floor(hours / 24)}d ${hours % 24}h`
  if (hours > 0) return `${hours}h ${minutes % 60}m`
  return minutes > 0 ? `${minutes}m` : '<1m'
}

function element(tag, content, className) {
  const node = document.createElement(tag)
  if (content !== undefined) node.textContent = content
  if (className) node.className = className
  return node
}

function health(node, label, tone) {
  node.textContent = label
  node.dataset.tone = tone
}

const components = [
  {
    key: 'node', title: 'Room manager', subtitle: 'KithMoot',
    capacity: ['Managed rooms', 'rooms', 'roomLimit', count],
    metrics: [
      ['Owner pairing', data => data.paired === true ? 'Paired' : data.paired === false ? 'Unpaired' : missing],
      ['Granted devices', data => count(data.devices)],
      ['Pending operations', data => count(data.pending)],
    ],
  },
  {
    key: 'spry', title: 'Spry', subtitle: 'STUN / TURN',
    capacity: ['Active allocations', 'allocations', 'capacity', count],
    metrics: [
      ['Forwarded since start', data => bytes(data.forwardedBytes)],
      ['Supervisor lease', data => lease(data.leaseActive)],
    ],
  },
  {
    key: 'wok', title: 'Wok', subtitle: 'Private room relay',
    capacity: ['Room storage', 'usedBytes', 'maxBytes', bytes],
    metrics: [
      ['Synced rooms', data => count(data.rooms)],
      ['Relay grants', data => count(data.devices)],
      ['Supervisor lease', data => lease(data.leaseActive)],
    ],
  },
  {
    key: 'wildbloom', title: 'Wildbloom', subtitle: 'Blob storage',
    capacity: ['Stored blob data', 'bytes', 'quotaBytes', bytes],
    metrics: [
      ['Blobs', data => count(data.blobs)],
      ['Reserved for uploads', data => bytes(data.reservedBytes)],
    ],
  },
]

const cards = components.map(component => {
  const card = element('section', undefined, 'panel component')
  const title = element('h2', component.title)
  title.id = `title-${component.key}`
  card.setAttribute('aria-labelledby', title.id)
  const heading = element('div', undefined, 'component-heading')
  const name = element('div')
  name.append(title, element('p', component.subtitle))
  const status = element('span', missing, 'health')
  heading.append(name, status)

  const [label] = component.capacity
  const headline = element('div', undefined, 'capacity')
  const amount = element('strong', missing)
  const meter = element('progress')
  meter.setAttribute('aria-label', label)
  meter.hidden = true
  headline.append(element('span', label), amount, meter)
  const detail = element('dl')
  const values = component.metrics.map(([description]) => {
    const value = element('dd', missing)
    detail.append(element('dt', description), value)
    return value
  })
  card.append(heading, headline, detail)
  byId('components').append(card)
  return { component, status, amount, meter, values }
})

const services = [
  ['spry', 'Managed rooms', 'This restarts the room manager, Spry and Wok together. Active calls and relay connections will disconnect.'],
  ['wildbloom', 'Wildbloom', 'This interrupts uploads and downloads in progress. Stored blobs are retained.'],
  ['gateway', 'Gateway', 'HTTPS, WebSocket and TURN-over-443 connections through the gateway will disconnect briefly.'],
]

function confirmRestart(key) {
  const [, name, warning] = services.find(([service]) => service === key)
  dialog.dataset.service = key
  byId('restart-title').textContent = `Restart ${name}?`
  byId('restart-description').textContent = warning
  dialog.showModal()
}

const rows = services.map(([key, name]) => {
  const row = element('tr')
  const title = element('th', name)
  title.scope = 'row'
  const status = element('span', missing, 'health')
  const state = element('td')
  state.append(status)
  const values = Array.from({ length: 4 }, () => element('td', missing, 'data'))
  const action = element('td')
  const restart = element('button', 'Restart', 'small')
  restart.type = 'button'
  restart.disabled = true
  restart.setAttribute('aria-label', `Restart ${name}`)
  restart.addEventListener('click', () => confirmRestart(key))
  const blocked = element('span', 'Shared network', 'muted')
  blocked.title = 'This container provides the network for other node services. Restart as part of the stack.'
  blocked.hidden = true
  action.append(restart, blocked)
  row.append(title, state, ...values, action)
  byId('containers').append(row)
  return { key, status, values, restart, blocked }
})

const sessionKey = 'forgesworn-node-operator'
let token
const fragment = location.hash.slice(1)
if (fragment) history.replaceState(null, '', location.pathname + location.search)
try {
  if (/^[A-Za-z0-9_-]{43}$/.test(fragment)) sessionStorage.setItem(sessionKey, fragment)
  token = sessionStorage.getItem(sessionKey)
} catch {
  token = /^[A-Za-z0-9_-]{43}$/.test(fragment) ? fragment : null
}

let busy = false
let snapshot
const serviceFields = fields({ count, bytes, lease })
const requestedService = new URLSearchParams(location.search).get('service')
const network = requestedService === 'network'
const selected = network || Object.hasOwn(serviceFields, requestedService) ? requestedService : null
const detail = serviceFields[selected]

for (const link of document.querySelectorAll('.views a')) {
  if (new URL(link.href).searchParams.get('service') === selected) {
    link.setAttribute('aria-current', 'page')
  }
}
if (network) {
  byId('overview').hidden = true
  byId('network-view').hidden = false
  byId('auto-refresh-control').hidden = true
} else if (detail) {
  byId('overview').hidden = true
  byId('service-detail').hidden = false
  byId('detail-heading').textContent = detail.title
  byId('detail-description').textContent = detail.description
  byId('diagnostics').hidden = !detail.checks
  detailRestart.addEventListener('click', () => confirmRestart(detail.container))
  renderDetail({})
}

function updateControls() {
  refreshButton.disabled = busy || !token
  for (const { key, restart } of rows) {
    restart.disabled = busy || !token || !snapshot?.services[key]?.canRestart
  }
  detailRestart.disabled = busy || !token || !snapshot?.services[detail?.container]?.canRestart
  runChecks.disabled = busy || !token || snapshot?.services.spry?.state !== 'running'
}

async function api(path, method = 'GET') {
  const result = await fetch(path, { method, headers: { Authorization: `Bearer ${token}` } })
  if (result.status === 401) {
    token = null
    try { sessionStorage.removeItem(sessionKey) } catch { /* Storage can be blocked. */ }
  }
  if (!result.ok) {
    const error = await result.json()
    throw new Error(error.error)
  }
  return result.status === 204 ? null : result.json()
}

function render(data) {
  snapshot = data
  byId('node-host').textContent = data.host || 'Managed rooms'
  let ready = true
  for (const { component, status, amount, meter, values } of cards) {
    const probe = data[component.key]
    const [label, used, limit, format] = component.capacity
    const healthy = component.key === 'wok' ? probe?.leaseActive === true
      : probe?.ready === true && (component.key !== 'spry' || probe.leaseActive === true)
    ready &&= Boolean(healthy)
    health(status, healthy ? 'Ready' : probe ? 'Degraded' : 'Unavailable', healthy ? 'ok' : 'warning')
    amount.textContent = usage(probe?.[used], probe?.[limit], format)
    meter.hidden = !Number.isFinite(probe?.[used]) || !(probe?.[limit] > 0)
    if (!meter.hidden) {
      meter.max = probe[limit]
      meter.value = probe[used]
      meter.setAttribute('aria-valuetext', `${label} ${amount.textContent}`)
    }
    values.forEach((value, index) => {
      value.textContent = component.metrics[index][1](probe ?? {})
    })
  }

  for (const { key, status, values, restart, blocked } of rows) {
    const service = data.services[key]
    const running = service?.state === 'running'
    const state = running ? service.health || 'running' : service?.state || 'absent'
    ready &&= state === 'healthy' || state === 'running'
    health(status, state[0].toUpperCase() + state.slice(1), state === 'healthy' ? 'ok' : 'neutral')
    const metrics = [service?.cpu, service?.memory?.split(' / ')[0],
      running ? uptime(service.startedAt) : missing, count(service?.restartCount)]
    values.forEach((cell, index) => { cell.textContent = metrics[index] || missing })
    blocked.hidden = !service?.networkShared
    restart.hidden = !blocked.hidden
  }

  const ports = byId('ports')
  ports.replaceChildren(...data.ports.map(({ address, port, target }) => {
    const [inside, protocol] = target.split('/')
    const host = address.includes(':') ? `[${address}]` : address
    return element('li', `${host}:${port}/${protocol}${inside === port ? '' : ` → ${inside}`}`)
  }))
  byId('network-note').textContent = data.ports.length > 0 ? 'Docker host bindings'
    : data.hostNetwork ? 'Services use the host network.' : 'No published bindings found.'
  health(summary, ready ? 'Node services ready' : 'Some services need attention', ready ? 'ok' : 'warning')
  checked.dateTime = data.checkedAt
  checked.textContent = `Checked ${new Date(data.checkedAt).toLocaleTimeString()}`
  if (detail) renderDetail(data)
}

function renderDetail(data) {
  const metrics = data[selected] ?? {}
  const container = data.services?.[detail.container] ?? {}
  const managed = detail.container === 'spry'
  detailRestart.textContent = managed ? 'Restart managed rooms' : `Restart ${detail.title}`
  detailRestart.hidden = Boolean(container.networkShared)
  byId('detail-blocked').hidden = !container.networkShared
  const groups = [
    ...(selected === 'gateway' && Object.hasOwn(data, 'linkHome') ? [
      ['Link home adapter', linkRows(data.linkHome).map(([label, value]) => [label, () => value])],
    ] : []),
    ...detail.groups,
    [managed ? 'Shared managed-room container' : 'Container', [
      ['State', () => container.state],
      ['Docker health', () => container.health],
      ['CPU', () => container.cpu],
      ['Memory used / limit', () => container.memory],
      ['Uptime', () => container.state === 'running' ? uptime(container.startedAt) : null],
      ['Restarts reported by Docker', () => count(container.restartCount)],
      ['Image', () => container.image],
    ]],
  ]
  byId('detail-fields').replaceChildren(...groups.map(([title, values]) => {
    const section = element('section', undefined, 'panel detail-panel')
    const list = element('dl')
    for (const [label, value] of values) {
      list.append(element('dt', label), element('dd', value(metrics, data) ?? missing))
    }
    section.append(element('h3', title), list)
    return section
  }))
}

async function refresh() {
  if (busy || !token) return
  busy = true
  updateControls()
  try {
    if (network) {
      const report = await api('/api/network')
      renderNetwork(report, element)
      byId('node-host').textContent = report.node?.hostname || 'Managed rooms'
      const complete = report.node?.surface.length > 0 && report.node.surface.every(response => response.status !== undefined)
      health(summary, complete ? 'Local audit complete' : 'Some gateway probes unavailable', complete ? 'ok' : 'warning')
      checked.dateTime = report.checkedAt
      checked.textContent = `Checked ${new Date(report.checkedAt).toLocaleTimeString()}`
    } else {
      render(await api('/api/status'))
    }
  } catch (error) {
    health(summary, error.message, 'warning')
    if (snapshot) checked.textContent = `Last check ${new Date(snapshot.checkedAt).toLocaleTimeString()}`
  } finally {
    busy = false
    updateControls()
  }
}

byId('cancel-restart').addEventListener('click', () => dialog.close())
byId('confirm-restart').addEventListener('click', async () => {
  const service = dialog.dataset.service
  dialog.close()
  if (busy || !token || !snapshot?.services[service]?.canRestart) return
  busy = true
  updateControls()
  health(summary, 'Restarting service…', 'neutral')
  try {
    await api(`/api/restart/${service}`, 'POST')
    byId('check-results').replaceChildren()
    byId('check-note').textContent = ''
  } catch (error) {
    health(summary, error.message, 'warning')
    return
  } finally {
    busy = false
    updateControls()
  }
  await refresh()
})

runChecks.addEventListener('click', async () => {
  if (busy || !token) return
  const note = byId('check-note')
  busy = true
  updateControls()
  note.textContent = 'Running checks…'
  byId('check-results').replaceChildren()
  try {
    const report = await api('/api/diagnostics')
    const relevant = report.checks.filter(check => detail.checks.some(key => (
      key === 'STUN-' ? check.name.startsWith(key) : check.name === key
    )))
    byId('check-results').replaceChildren(...relevant.map(check => {
      const row = element('li')
      const result = element('span', undefined, 'health')
      health(result, check.ok ? 'Passed' : 'Failed', check.ok ? 'ok' : 'warning')
      row.append(element('span', checkLabel(check.name)), result)
      return row
    }))
    note.textContent = relevant.length
      ? `Checked ${new Date(report.checkedAt).toLocaleTimeString()}`
      : 'No checks reported for this service.'
  } catch (error) {
    note.textContent = error.message
  } finally {
    busy = false
    updateControls()
  }
})

refreshButton.addEventListener('click', refresh)
updateControls()
if (token) {
  refresh()
  if (!network) setInterval(() => {
    if (byId('auto-refresh').checked && !document.hidden && !dialog.open) refresh()
  }, 15_000)
} else {
  health(summary, 'Open node admin from the host command to view stats.', 'neutral')
}
