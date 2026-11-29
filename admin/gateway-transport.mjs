// The dashboard sends this prelude and its selected probe to the managed-room
// runtime together, so the installed container does not need a dashboard mount.
import { readFile } from 'node:fs/promises'
import { once } from 'node:events'
import { connect as connectTcp } from 'node:net'
import { request } from 'node:https'
import { connect as connectTls, getCACertificates } from 'node:tls'

async function gatewayTransport(configuration, linkHome, port = linkHome ? 9445 : 443) {
  const certificate = await readFile(configuration.certificate, 'utf8').catch(() => null)
  const trust = certificate ? { ca: [...getCACertificates(), certificate] } : {}
  async function linkTls(servername, signal, options = {}) {
    const raw = connectTcp({ host: '127.0.0.1', port, signal })
    try {
      await once(raw, 'connect')
      raw.write(`PROXY TCP4 127.0.0.1 127.0.0.1 ${raw.localPort} ${port}\r\n`)
      const socket = connectTls({ ...trust, ...options, socket: raw, servername, signal })
      await once(socket, 'secureConnect')
      return socket
    } catch (error) {
      raw.destroy()
      throw error
    }
  }

  function gatewayRequest(options, callback) {
    const signal = AbortSignal.timeout(2500)
    // Keep the canonical SNI and Host on both profiles without any DNS lookup.
    const transport = linkHome ? {
      createConnection(_options, done) {
        linkTls(configuration.host, signal).then(socket => done(null, socket), done)
      },
    } : { agent: false }
    return request({
      host: '127.0.0.1', port, servername: configuration.host,
      ...trust, ...transport, signal, ...options,
      headers: { Host: configuration.host, Connection: 'close', ...options.headers },
    }, callback)
  }
  function directTurnTls(host, port, signal) {
    return connectTls({ ...trust, host, port, servername: configuration.host, signal, ALPNProtocols: ['stun.turn'] })
  }
  return { gatewayRequest, linkTls, directTurnTls }
}
