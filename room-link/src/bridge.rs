use std::fs;
use std::net::{IpAddr, Ipv4Addr, SocketAddr};
use std::os::unix::fs::PermissionsExt;
use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::time::Duration;

use anyhow::{Result, ensure};
use link_endpoint::{Card, Endpoint, NodeId, PathStatus, Session, Stream};
use tokio::io::{AsyncRead, AsyncWrite, AsyncWriteExt, copy_bidirectional};
use tokio::net::{TcpListener, TcpStream, UnixListener, UnixStream};
use tokio::sync::{Semaphore, watch};
use tokio::time::{sleep, timeout};

pub const ROOM_GATEWAY: SocketAddr = SocketAddr::new(IpAddr::V4(Ipv4Addr::LOCALHOST), 9445);
const STREAM_CREDIT_BATCH_DIVISOR: u16 = 8;
// Link takes a u16 stream budget and reserves one more stream for control.
pub const MAX_CONNECTIONS: u16 = u16::MAX - u16::MAX / STREAM_CREDIT_BATCH_DIVISOR - 1;
const CONNECT_TIMEOUT: Duration = Duration::from_secs(5);
const RETRY_DELAY: Duration = Duration::from_secs(2);

pub enum Ingress {
    Tcp(TcpListener),
    ProxySocket(ProxySocket),
}

pub struct ProxySocket {
    listener: UnixListener,
    path: PathBuf,
}

impl ProxySocket {
    pub fn bind(path: PathBuf) -> Result<Self> {
        let parent = path
            .parent()
            .filter(|parent| !parent.as_os_str().is_empty())
            .unwrap_or_else(|| Path::new("."));
        let directory = fs::metadata(parent)?;
        ensure!(
            directory.is_dir() && directory.permissions().mode() & 0o027 == 0,
            "the proxy socket must be in a private directory (such as mode 0750)"
        );
        let socket = Self {
            listener: UnixListener::bind(&path)?,
            path,
        };
        fs::set_permissions(&socket.path, fs::Permissions::from_mode(0o660))?;
        Ok(socket)
    }
}

impl Drop for ProxySocket {
    fn drop(&mut self) {
        let _ = fs::remove_file(&self.path);
    }
}

enum Client {
    Tcp(TcpStream, SocketAddr),
    ProxySocket(UnixStream),
}

impl Ingress {
    async fn accept(&self) -> Result<Client> {
        match self {
            Self::Tcp(listener) => {
                let (stream, source) = listener.accept().await?;
                Ok(Client::Tcp(stream, source))
            }
            Self::ProxySocket(socket) => {
                let (stream, _) = socket.listener.accept().await?;
                Ok(Client::ProxySocket(stream))
            }
        }
    }
}

pub async fn edge(
    endpoint: &Endpoint,
    peer: NodeId,
    ingress: Ingress,
    max_connections: u16,
) -> Result<()> {
    let (active, sessions) = watch::channel(None);
    tokio::try_join!(
        accept_home(endpoint, peer, active),
        serve_clients(ingress, sessions, max_connections)
    )?;
    Ok(())
}

async fn accept_home(
    endpoint: &Endpoint,
    peer: NodeId,
    active: watch::Sender<Option<Arc<Session>>>,
) -> Result<()> {
    loop {
        let session = endpoint.accept().await?;
        if session.peer() != peer {
            session.close(1).await;
            continue;
        }
        active.send_replace(Some(Arc::new(session)));
        println!("Home node connected through Link");
    }
}

async fn serve_clients(
    ingress: Ingress,
    sessions: watch::Receiver<Option<Arc<Session>>>,
    max_connections: u16,
) -> Result<()> {
    let capacity = Arc::new(Semaphore::new(usize::from(max_connections)));
    loop {
        let client = ingress.accept().await?;
        let session = sessions.borrow().clone();
        let Some(session) =
            session.filter(|s| !s.is_closed() && s.path().status == PathStatus::Relayed)
        else {
            continue;
        };
        let Ok(permit) = capacity.clone().try_acquire_owned() else {
            continue;
        };
        tokio::spawn(async move {
            let _permit = permit;
            let _ = forward_client(client, &session).await;
        });
    }
}

async fn forward_client(client: Client, session: &Session) -> Result<()> {
    match client {
        Client::Tcp(tcp, source) => {
            tcp.set_nodelay(true)?;
            let header = proxy_header(source, tcp.local_addr()?);
            forward_stream(tcp, header.as_bytes(), session).await
        }
        // Only the trusted front proxy can reach this socket. The home gateway
        // reads the original PROXY header followed by the client's TLS bytes.
        Client::ProxySocket(stream) => forward_stream(stream, &[], session).await,
    }
}

async fn forward_stream(
    mut client: impl AsyncRead + AsyncWrite + Unpin,
    prefix: &[u8],
    session: &Session,
) -> Result<()> {
    let mut remote = timeout(CONNECT_TIMEOUT, async {
        let mut remote = session.open_stream().await?;
        remote.write_all(prefix).await?;
        Ok::<Stream, anyhow::Error>(remote)
    })
    .await??;
    copy_bidirectional(&mut client, &mut remote).await?;
    Ok(())
}

fn proxy_header(source: SocketAddr, destination: SocketAddr) -> String {
    let source_ip = source.ip().to_canonical();
    let destination_ip = destination.ip().to_canonical();
    let family = if source_ip.is_ipv4() { "TCP4" } else { "TCP6" };
    format!(
        "PROXY {family} {source_ip} {destination_ip} {} {}\r\n",
        source.port(),
        destination.port()
    )
}

pub async fn home(
    endpoint: &Endpoint,
    card: &Card,
    target: SocketAddr,
    max_connections: u16,
) -> Result<()> {
    let capacity = Arc::new(Semaphore::new(usize::from(max_connections)));
    // Quinn can withhold up to 1/8 of the stream window in retired credit.
    // Allow for that batch, counting the control stream in the window.
    let stream_budget = max_connections + (max_connections + 1) / (STREAM_CREDIT_BATCH_DIVISOR - 1);
    loop {
        if let Ok(session) = endpoint.connect(card).await {
            session.set_incoming_application_stream_limit(stream_budget);
            println!("Connected to the room edge through Link");
            while let Ok(mut stream) = session.accept_stream().await {
                let Ok(permit) = capacity.clone().try_acquire_owned() else {
                    let _ = stream.send.reset(1u32.into());
                    let _ = stream.recv.stop(1u32.into());
                    continue;
                };
                tokio::spawn(async move {
                    let _permit = permit;
                    let _ = forward_to_gateway(stream, target).await;
                });
            }
        }
        sleep(RETRY_DELAY).await;
    }
}

async fn forward_to_gateway(mut stream: Stream, target: SocketAddr) -> Result<()> {
    let mut tcp = timeout(CONNECT_TIMEOUT, TcpStream::connect(target)).await??;
    tcp.set_nodelay(true)?;
    copy_bidirectional(&mut stream, &mut tcp).await?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::pair::{Pair, Relay, Role};
    use anyhow::Context;
    use link_relay::{RelayConfig, TlsMaterial};
    use tokio::io::{AsyncBufReadExt, AsyncReadExt, BufReader};

    #[tokio::test]
    async fn proxy_socket_requires_a_private_directory_and_cleans_up() -> Result<()> {
        let directory = tempfile::tempdir()?;
        let path = directory.path().join("rooms.sock");
        fs::set_permissions(directory.path(), fs::Permissions::from_mode(0o755))?;
        assert!(ProxySocket::bind(path.clone()).is_err());
        assert!(!path.exists());
        fs::set_permissions(directory.path(), fs::Permissions::from_mode(0o750))?;
        let ingress = Ingress::ProxySocket(ProxySocket::bind(path.clone())?);
        assert_eq!(fs::metadata(&path)?.permissions().mode() & 0o777, 0o660);
        let _proxy = UnixStream::connect(&path).await?;
        assert!(matches!(ingress.accept().await?, Client::ProxySocket(_)));
        drop(ingress);
        assert!(!path.exists());
        Ok(())
    }

    #[tokio::test]
    async fn pairs_for_tcp_and_accepts_a_fresh_home_after_disconnect() -> Result<()> {
        let max_connections = 144;
        let mut config = RelayConfig::default();
        let tls = TlsMaterial::self_signed(&config.hosts)?;
        let pin = tls.fingerprint();
        config.tls = Some(tls);
        let relay = link_relay::start(config).await?;
        let directory = tempfile::tempdir()?;
        let state = directory.path().join("pair");
        Pair::provision(&state, Relay::new(relay.url("127.0.0.1"), Some(pin))?)?;
        let edge_pair = Pair::load(&state.join("edge.json"), Role::Edge)?;
        let home_pair = Pair::load(&state.join("home.json"), Role::Home)?;
        let edge_endpoint = edge_pair.open(None).await?;
        let ingress = TcpListener::bind("127.0.0.1:0").await?;
        let address = ingress.local_addr()?;
        let edge_task = tokio::spawn(async move {
            edge(
                &edge_endpoint,
                edge_pair.peer(),
                Ingress::Tcp(ingress),
                max_connections,
            )
            .await
        });
        let gateway = TcpListener::bind("127.0.0.1:0").await?;
        let target = gateway.local_addr()?;

        let mut refused = TcpStream::connect(address).await?;
        assert_eq!(timeout(CONNECT_TIMEOUT, refused.read(&mut [0])).await??, 0);

        for _ in 0..2 {
            let endpoint = home_pair.open(None).await?;
            let card = home_pair.edge_card()?;
            let (done, stop) = tokio::sync::oneshot::channel::<()>();
            let home_task = tokio::spawn(async move {
                tokio::select! {
                    result = home(&endpoint, &card, target, max_connections) => result?,
                    _ = stop => {}
                }
                endpoint.close().await;
                Ok::<(), anyhow::Error>(())
            });
            timeout(Duration::from_secs(15), exchange(address, &gateway))
                .await
                .context("waiting for the authenticated route")??;
            timeout(
                Duration::from_secs(15),
                exchange_concurrently(address, &gateway, max_connections),
            )
            .await
            .context("exercising the configured connection budget")??;
            done.send(())
                .map_err(|_| anyhow::anyhow!("home task stopped early"))?;
            home_task.await??;
        }

        edge_task.abort();
        relay.shutdown();
        Ok(())
    }

    async fn exchange_concurrently(
        edge: SocketAddr,
        gateway: &TcpListener,
        max_connections: u16,
    ) -> Result<()> {
        let mut held = Vec::new();
        for marker in 0..max_connections {
            let mut client = TcpStream::connect(edge).await?;
            let source = client.local_addr()?;
            client.write_u16(marker).await?;

            let (backend, _) = tokio::select! {
                accepted = gateway.accept() => accepted?,
                ended = client.read_u8() => {
                    anyhow::bail!("client {marker} ended before reaching the gateway ({ended:?})");
                }
            };
            let mut backend = BufReader::new(backend);
            let mut header = String::new();
            backend.read_line(&mut header).await?;
            assert_eq!(header, proxy_header(source, edge));
            assert_eq!(backend.read_u16().await?, marker);
            held.push((marker, client, backend));
        }
        let mut extra = TcpStream::connect(edge).await?;
        assert_eq!(timeout(CONNECT_TIMEOUT, extra.read(&mut [0])).await??, 0);

        for (marker, client, backend) in &mut held {
            backend.write_u16(*marker).await?;
            assert_eq!(client.read_u16().await?, *marker);
        }

        let (_, mut client, mut backend) = held.pop().expect("a forwarded connection");
        client.shutdown().await?;
        backend.shutdown().await?;
        assert_eq!(client.read(&mut [0]).await?, 0);
        assert_eq!(backend.read(&mut [0]).await?, 0);
        exchange(edge, gateway).await
    }

    async fn exchange(edge: SocketAddr, gateway: &TcpListener) -> Result<()> {
        // Exercise the public listener while it goes from unavailable to paired.
        let client = async {
            loop {
                let mut connection = TcpStream::connect(edge).await?;
                let source = connection.local_addr()?;
                let mut response = Vec::new();
                if connection
                    .write_all(b"opaque application bytes")
                    .await
                    .is_ok()
                    && connection.shutdown().await.is_ok()
                    && connection.read_to_end(&mut response).await.is_ok()
                    && response == b"reply"
                {
                    return Ok::<_, anyhow::Error>(source);
                }
                sleep(Duration::from_millis(50)).await;
            }
        };
        let backend = async {
            let (stream, _) = gateway.accept().await?;
            let mut stream = BufReader::new(stream);
            let mut header = String::new();
            stream.read_line(&mut header).await?;
            let mut bytes = Vec::new();
            stream.read_to_end(&mut bytes).await?;
            assert_eq!(bytes, b"opaque application bytes");
            stream.write_all(b"reply").await?;
            Ok::<_, anyhow::Error>(header)
        };
        let (source, header) = tokio::try_join!(client, backend)?;
        assert_eq!(header, proxy_header(source, edge));
        Ok(())
    }
}
