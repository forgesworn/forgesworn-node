use std::io;
use std::net::{IpAddr, Ipv4Addr, SocketAddr};
use std::sync::Arc;
use std::time::Duration;

use crate::socket::{AcceptRetry, PrivateSocket};
use crate::status::Activity;
use anyhow::Result;
use link_endpoint::{Card, Endpoint, NodeId, Session, Stream};
use tokio::io::{AsyncRead, AsyncWrite, AsyncWriteExt, copy_bidirectional};
use tokio::net::{TcpListener, TcpStream, UnixStream};
use tokio::time::{Instant, sleep, timeout};

pub const ROOM_GATEWAY: SocketAddr = SocketAddr::new(IpAddr::V4(Ipv4Addr::LOCALHOST), 9445);
const STREAM_CREDIT_BATCH_DIVISOR: u16 = 8;
// Link takes a u16 stream budget and reserves one more stream for control.
pub const MAX_CONNECTIONS: u16 = u16::MAX - u16::MAX / STREAM_CREDIT_BATCH_DIVISOR - 1;
const CONNECT_TIMEOUT: Duration = Duration::from_secs(5);
const RETRY_DELAY: Duration = Duration::from_secs(2);
// Link logs each failed attempt on both adapters. While attempts keep failing,
// start them no more often than this, as Link's relay client backs off.
const MAX_RETRY_DELAY: Duration = Duration::from_secs(30);

pub enum Ingress {
    Tcp(TcpListener),
    ProxySocket(PrivateSocket),
}

enum Client {
    Tcp(TcpStream, SocketAddr),
    ProxySocket(UnixStream),
}

impl Ingress {
    async fn accept(&self) -> io::Result<Client> {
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

    async fn next_client(&self, retry: &mut AcceptRetry) -> Client {
        loop {
            match self.accept().await {
                Ok(client) => return client,
                Err(error) => retry.failed(error).await,
            }
        }
    }
}

pub async fn edge(
    endpoint: &Endpoint,
    peer: NodeId,
    ingress: Ingress,
    activity: Arc<Activity>,
) -> Result<()> {
    tokio::try_join!(
        accept_home(endpoint, peer, &activity),
        serve_clients(ingress, &activity)
    )?;
    Ok(())
}

async fn accept_home(endpoint: &Endpoint, peer: NodeId, activity: &Activity) -> Result<()> {
    loop {
        let session = endpoint.accept().await?;
        if session.peer() != peer {
            session.close(1).await;
            continue;
        }
        activity.set_peer(Some(Arc::new(session)));
        println!("Home node connected through Link");
    }
}

async fn serve_clients(ingress: Ingress, activity: &Arc<Activity>) -> Result<()> {
    let mut retry = AcceptRetry::new("room");
    loop {
        let client = ingress.next_client(&mut retry).await;
        let Some(session) = activity.connected_peer() else {
            activity.record_no_peer();
            continue;
        };
        let Some(permit) = activity.admit() else {
            continue;
        };
        let activity = activity.clone();
        tokio::spawn(async move {
            let _permit = permit;
            let _ = forward_client(client, &session, &activity).await;
        });
    }
}

async fn forward_client(client: Client, session: &Session, activity: &Activity) -> Result<()> {
    match client {
        Client::Tcp(tcp, source) => {
            tcp.set_nodelay(true)?;
            let header = proxy_header(source, tcp.local_addr()?);
            forward_stream(tcp, header.as_bytes(), session, activity).await
        }
        // Only the trusted front proxy can reach this socket. The home gateway
        // reads the original PROXY header followed by the client's TLS bytes.
        Client::ProxySocket(stream) => forward_stream(stream, &[], session, activity).await,
    }
}

async fn forward_stream(
    mut client: impl AsyncRead + AsyncWrite + Unpin,
    prefix: &[u8],
    session: &Session,
    activity: &Activity,
) -> Result<()> {
    let mut remote = timeout(CONNECT_TIMEOUT, async {
        let mut remote = session.open_stream().await?;
        remote.write_all(prefix).await?;
        Ok::<Stream, anyhow::Error>(remote)
    })
    .await
    .map_err(anyhow::Error::from)
    .and_then(|stream| stream)
    .inspect_err(|_| activity.record_setup_failure())?;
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
    activity: Arc<Activity>,
) -> Result<()> {
    let max_connections = activity.limit;
    // Quinn can withhold up to 1/8 of the stream window in retired credit.
    // Allow for that batch, counting the control stream in the window.
    let stream_budget = max_connections + (max_connections + 1) / (STREAM_CREDIT_BATCH_DIVISOR - 1);
    let mut last_failure = None;
    let mut retry = RETRY_DELAY;
    loop {
        let started = Instant::now();
        match endpoint.connect(card).await {
            Ok(session) => {
                last_failure = None;
                retry = RETRY_DELAY;
                serve_edge_session(session, stream_budget, target, &activity).await;
                println!("Link session to the room edge closed. Reconnecting.");
            }
            Err(reason) => {
                activity.record_connect_failure(reason);
                // Retries usually fail for the same reason. Report changes.
                if last_failure.replace(reason) != Some(reason) {
                    eprintln!(
                        "Could not open a Link session to the room edge: {reason}. Retrying. \
                         Any relay connection errors are logged above."
                    );
                }
            }
        }
        // A slow failure, such as a handshake timeout, already spaced attempts.
        sleep(retry.saturating_sub(started.elapsed()).max(RETRY_DELAY)).await;
        if last_failure.is_some() {
            retry = (retry * 2).min(MAX_RETRY_DELAY);
        }
    }
}

async fn serve_edge_session(
    session: Session,
    stream_budget: u16,
    target: SocketAddr,
    activity: &Arc<Activity>,
) {
    let session = Arc::new(session);
    activity.set_peer(Some(session.clone()));
    session.set_incoming_application_stream_limit(stream_budget);
    println!("Connected to the room edge through Link");
    while let Ok(mut stream) = session.accept_stream().await {
        let Some(permit) = activity.admit() else {
            let _ = stream.send.reset(1u32.into());
            let _ = stream.recv.stop(1u32.into());
            continue;
        };
        let activity = activity.clone();
        tokio::spawn(async move {
            let _permit = permit;
            let _ = forward_to_gateway(stream, target, &activity).await;
        });
    }
    activity.set_peer(None);
}

async fn forward_to_gateway(
    mut stream: Stream,
    target: SocketAddr,
    activity: &Activity,
) -> Result<()> {
    let mut tcp = timeout(CONNECT_TIMEOUT, TcpStream::connect(target))
        .await
        .map_err(std::io::Error::other)
        .and_then(|connection| connection)
        .inspect_err(|_| activity.record_setup_failure())?;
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
    use std::fs;
    use std::os::unix::fs::PermissionsExt;
    use tokio::io::{AsyncBufReadExt, AsyncReadExt, BufReader};

    #[tokio::test]
    async fn proxy_socket_requires_a_private_directory_and_cleans_up() -> Result<()> {
        let directory = tempfile::tempdir()?;
        let path = directory.path().join("rooms.sock");
        fs::set_permissions(directory.path(), fs::Permissions::from_mode(0o755))?;
        assert!(PrivateSocket::bind(path.clone()).is_err());
        assert!(!path.exists());
        fs::set_permissions(directory.path(), fs::Permissions::from_mode(0o750))?;
        let ingress = Ingress::ProxySocket(PrivateSocket::bind(path.clone())?);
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
        let edge_activity = Arc::new(Activity::new(Role::Edge, max_connections));
        let edge_stats = edge_activity.clone();
        let edge_task = tokio::spawn(async move {
            edge(
                &edge_endpoint,
                edge_pair.peer(),
                Ingress::Tcp(ingress),
                edge_activity,
            )
            .await
        });
        let gateway = TcpListener::bind("127.0.0.1:0").await?;
        let target = gateway.local_addr()?;

        let mut refused = TcpStream::connect(address).await?;
        assert_eq!(timeout(CONNECT_TIMEOUT, refused.read(&mut [0])).await??, 0);

        assert_eq!(edge_stats.snapshot().refused_no_peer, 1);
        for round in 1..=2 {
            let endpoint = home_pair.open(None).await?;
            let card = home_pair.edge_card()?;
            let (done, stop) = tokio::sync::oneshot::channel::<()>();
            let home_stats = Arc::new(Activity::new(Role::Home, max_connections));
            let home_activity = home_stats.clone();
            let home_task = tokio::spawn(async move {
                tokio::select! {
                    result = home(&endpoint, &card, target, home_activity) => result?,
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
                exchange_concurrently(address, &gateway, &home_stats, &edge_stats),
            )
            .await
            .context("exercising the configured connection budget")??;
            assert_eq!(edge_stats.snapshot().refused_capacity, round);
            done.send(())
                .map_err(|_| anyhow::anyhow!("home task stopped early"))?;
            home_task.await??;
            timeout(CONNECT_TIMEOUT, async {
                while edge_stats.snapshot().peer_connected {
                    sleep(Duration::from_millis(10)).await;
                }
            })
            .await?;
        }

        edge_task.abort();
        relay.shutdown();
        Ok(())
    }

    #[tokio::test]
    async fn home_status_tracks_edge_loss_and_reconnect_with_the_same_adapter() -> Result<()> {
        let mut config = RelayConfig::default();
        let tls = TlsMaterial::self_signed(&config.hosts)?;
        let pin = tls.fingerprint();
        config.tls = Some(tls);
        let relay = link_relay::start(config).await?;
        let directory = tempfile::tempdir()?;
        let state = directory.path().join("pair");
        Pair::provision(&state, Relay::new(relay.url("127.0.0.1"), Some(pin))?)?;
        let home_pair = Pair::load(&state.join("home.json"), Role::Home)?;
        let edge_pair = Pair::load(&state.join("edge.json"), Role::Edge)?;
        let edge_endpoint = edge_pair.open(None).await?;
        let home_endpoint = home_pair.open(None).await?;
        let card = home_pair.edge_card()?;
        let gateway = TcpListener::bind("127.0.0.1:0").await?;
        let target = gateway.local_addr()?;
        let activity = Arc::new(Activity::new(Role::Home, 7));
        let home_task = tokio::spawn({
            let activity = activity.clone();
            async move { home(&home_endpoint, &card, target, activity).await }
        });
        timeout(Duration::from_secs(15), async {
            let first = edge_endpoint.accept().await?;
            let mut held = Vec::new();
            for _ in 0..7 {
                let mut stream = first.open_stream().await?;
                stream.write_all(b"x").await?;
                let (mut tcp, _) = gateway.accept().await?;
                assert_eq!(tcp.read_u8().await?, b'x');
                held.push((stream, tcp));
            }
            // The transport budget includes retirement slack. The home cap
            // must still refuse extra work from this authenticated peer.
            let mut extra = first.open_stream().await?;
            extra.write_all(b"x").await?;
            assert!(extra.read_u8().await.is_err());
            let snapshot = activity.snapshot();
            assert!(snapshot.peer_connected);
            assert_eq!(snapshot.active_streams, 7);
            assert_eq!(snapshot.refused_capacity, 1);

            first.close(0).await;
            drop(held);
            while activity.snapshot().peer_connected {
                sleep(Duration::from_millis(10)).await;
            }
            let second = edge_endpoint.accept().await?;
            let mut new_stream = second.open_stream().await?;
            new_stream.write_all(b"y").await?;
            let (mut tcp, _) = gateway.accept().await?;
            assert_eq!(tcp.read_u8().await?, b'y');
            assert!(activity.snapshot().peer_connected);
            assert_eq!(activity.snapshot().refused_capacity, 1);
            Ok::<_, anyhow::Error>(())
        })
        .await
        .context("home reconnect and local refusal reporting")??;
        home_task.abort();
        let _ = home_task.await;
        edge_endpoint.close().await;
        relay.shutdown();
        Ok(())
    }

    async fn exchange_concurrently(
        edge: SocketAddr,
        gateway: &TcpListener,
        home_stats: &Activity,
        edge_stats: &Activity,
    ) -> Result<()> {
        let max_connections = home_stats.snapshot().max_streams;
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
        for stats in [home_stats, edge_stats] {
            assert!(stats.snapshot().peer_connected);
            assert_eq!(stats.snapshot().active_streams, max_connections);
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
