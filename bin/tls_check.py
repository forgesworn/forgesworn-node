"""Test a local server certificate with the caller's trust policy, without opening sockets."""
import ssl


def handshake(client_context, server_context, name):
    client_input, client_output = ssl.MemoryBIO(), ssl.MemoryBIO()
    server_input, server_output = ssl.MemoryBIO(), ssl.MemoryBIO()
    client = client_context.wrap_bio(client_input, client_output, server_hostname=name)
    server = server_context.wrap_bio(server_input, server_output, server_side=True)
    client_ready = server_ready = False
    for _ in range(8):
        try:
            client.do_handshake()
            client_ready = True
        except ssl.SSLWantReadError:
            pass
        server_input.write(client_output.read())
        try:
            server.do_handshake()
            server_ready = True
        except ssl.SSLWantReadError:
            pass
        client_input.write(server_output.read())
        if client_ready and server_ready:
            return client.getpeercert()
    raise RuntimeError(f"TLS validation did not complete for {name}")
