const maxResponseBytes = 8192
const invalidResponse = JSON.stringify({ error: 'invalid-link-credentials' })

function issued(r) {
    return r.method === 'POST' && r.status === 200
}

function headers(r) {
    if (!issued(r)) return
    delete r.headersOut['Content-Length']
    delete r.headersOut.ETag
}

function filterCredentials(bytes, host) {
    try {
        const value = JSON.parse(bytes.toString())
        const endpoint = 'turns:turn.' + host + ':443?transport=tcp'
        if (value && Array.isArray(value.urls) && value.urls.includes(endpoint)) {
            value.urls = [endpoint]
            return JSON.stringify(value)
        }
    } catch (error) {
        // Fail closed on an invalid upstream response without logging it.
    }
    return invalidResponse
}

function body(r, data, flags) {
    if (!issued(r)) {
        r.sendBuffer(data, flags)
        r.done()
        return
    }

    if (r.variables.link_credentials_oversize === '0') {
        const previous = r.rawVariables.link_credentials_body
        if (previous.length + data.length > maxResponseBytes) {
            r.variables.link_credentials_oversize = '1'
        } else {
            r.rawVariables.link_credentials_body = Buffer.concat([previous, data])
        }
    }
    if (!flags.last) return

    const response = r.variables.link_credentials_oversize === '0'
        ? filterCredentials(r.rawVariables.link_credentials_body, r.variables.host)
        : invalidResponse
    r.sendBuffer(response, flags)
}

export default { headers, body }
