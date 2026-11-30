//! The edge keeps the connections it carries when it cannot accept a new one.
use std::fs;
use std::io::{self, BufRead, BufReader, Read};
use std::net::{SocketAddr, TcpListener as StdTcpListener};
use std::os::unix::fs::PermissionsExt;
use std::os::unix::net::UnixStream;
use std::os::unix::process::CommandExt;
use std::process::{Child, Command, Stdio};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use anyhow::{Context, Result, ensure};
use link_relay::{RelayConfig, TlsMaterial};
use tokio::io::{AsyncBufReadExt, AsyncReadExt, AsyncWriteExt, BufReader as AsyncBufReader};
use tokio::net::{TcpListener, TcpStream};
use tokio::task::JoinHandle;
use tokio::time::{sleep, timeout};

const ADAPTER: &str = env!("CARGO_BIN_EXE_forgesworn-room-link");
// The home adapter forwards only to this loopback room gateway.
const ROOM_GATEWAY: &str = "127.0.0.1:9445";
// Enough for the edge to start and carry a few dozen connections.
const EDGE_DESCRIPTORS: libc::rlim_t = 48;
const FORWARD_WAIT: Duration = Duration::from_secs(3);

/// A running adapter whose stdout and stderr are collected into one log.
struct Adapter {
    child: Child,
    log: Arc<Mutex<String>>,
}

impl Adapter {
    fn spawn(mut command: Command) -> Result<Self> {
        let mut child = command
            .stdin(Stdio::null())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .spawn()?;
        let log = Arc::new(Mutex::new(String::new()));
        let outputs: [Option<Box<dyn Read + Send>>; 2] = [
            child.stdout.take().map(|output| Box::new(output) as _),
            child.stderr.take().map(|output| Box::new(output) as _),
        ];
        for output in outputs.into_iter().flatten() {
            let log = log.clone();
            std::thread::spawn(move || {
                for line in BufReader::new(output).lines().map_while(Result::ok) {
                    let mut log = log.lock().expect("log lock");
                    log.push_str(&line);
                    log.push('\n');
                }
            });
        }
        Ok(Self { child, log })
    }

    fn log(&self) -> String {
        self.log.lock().expect("log lock").clone()
    }

    fn running(&mut self) -> Result<bool> {
        Ok(self.child.try_wait()?.is_none())
    }

    async fn wait_for(&mut self, text: &str, within: Duration) -> Result<()> {
        let deadline = Instant::now() + within;
        while !self.log().contains(text) {
            ensure!(
                self.running()?,
                "the adapter exited before logging {text:?}:\n{}",
                self.log()
            );
            ensure!(Instant::now() < deadline, "no {text:?} in:\n{}", self.log());
            sleep(Duration::from_millis(50)).await;
        }
        Ok(())
    }
}

impl Drop for Adapter {
    fn drop(&mut self) {
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

fn limit_descriptors(count: libc::rlim_t) -> io::Result<()> {
    let mut limit = libc::rlimit {
        rlim_cur: 0,
        rlim_max: 0,
    };
    // SAFETY: both calls only read or write `limit`.
    if unsafe { libc::getrlimit(libc::RLIMIT_NOFILE, &mut limit) } != 0 {
        return Err(io::Error::last_os_error());
    }
    limit.rlim_cur = count.min(limit.rlim_max);
    if unsafe { libc::setrlimit(libc::RLIMIT_NOFILE, &limit) } != 0 {
        return Err(io::Error::last_os_error());
    }
    Ok(())
}

/// Accept the next connection the home adapter forwards to the gateway and
/// read the client's PROXY header and its one-byte marker.
async fn forwarded(
    gateway: &TcpListener,
    within: Duration,
) -> Result<Option<(u8, AsyncBufReader<TcpStream>)>> {
    let Ok(accepted) = timeout(within, gateway.accept()).await else {
        return Ok(None);
    };
    let mut stream = AsyncBufReader::new(accepted?.0);
    let marker = timeout(FORWARD_WAIT, async {
        let mut header = String::new();
        stream.read_line(&mut header).await?;
        ensure!(header.starts_with("PROXY TCP4 127.0.0.1 "), "{header:?}");
        Ok(stream.read_u8().await?)
    })
    .await
    .context("reading a forwarded connection")??;
    Ok(Some((marker, stream)))
}

/// Echo each forwarded marker back and check it reaches the client that sent it.
async fn round_trip(
    clients: &mut [(u8, TcpStream)],
    backends: &mut [(u8, AsyncBufReader<TcpStream>)],
) -> Result<()> {
    for (marker, backend) in backends {
        backend.write_u8(*marker).await?;
        let (_, client) = clients
            .iter_mut()
            .find(|(sent, _)| sent == marker)
            .context("a marker no client sent")?;
        ensure!(
            client.read_u8().await? == *marker,
            "connection {marker} broke"
        );
    }
    Ok(())
}

/// Keep trying to reach the gateway as a guest would, until the marker comes
/// back. While the edge is out of descriptors, Linux leaves the connection
/// queued and macOS resets it, so reconnect after a reset.
fn persistent_client(
    listen: SocketAddr,
    marker: u8,
    mut client: TcpStream,
) -> JoinHandle<Result<TcpStream>> {
    tokio::spawn(async move {
        loop {
            if let Ok(echo) = client.read_u8().await {
                ensure!(echo == marker, "client {marker} received {echo}");
                return Ok(client);
            }
            sleep(Duration::from_millis(50)).await;
            client = TcpStream::connect(listen).await?;
            // A reset before this write shows up in the next read.
            let _ = client.write_u8(marker).await;
        }
    })
}

/// Wait for a persistent client to be forwarded and answer it.
async fn admitted(
    gateway: &TcpListener,
    client: JoinHandle<Result<TcpStream>>,
) -> Result<((u8, TcpStream), (u8, AsyncBufReader<TcpStream>))> {
    let (marker, mut backend) = forwarded(gateway, Duration::from_secs(5))
        .await?
        .context("a refused client was never forwarded")?;
    backend.write_u8(marker).await?;
    let client = timeout(FORWARD_WAIT, client)
        .await
        .context("the forwarded client never received its reply")???;
    Ok(((marker, client), (marker, backend)))
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn edge_keeps_its_connections_while_out_of_file_descriptors() -> Result<()> {
    let gateway = TcpListener::bind(ROOM_GATEWAY)
        .await
        .context("this test needs port 9445 free for the home adapter's gateway")?;
    let mut config = RelayConfig::default();
    let tls = TlsMaterial::self_signed(&config.hosts)?;
    let pin = tls.fingerprint();
    config.tls = Some(tls);
    let relay = link_relay::start(config).await?;
    let directory = tempfile::tempdir()?;
    let pair = directory.path().join("pair");
    let url = relay.url("127.0.0.1");
    let provisioned = Command::new(ADAPTER)
        .args([
            "provision",
            "--relay",
            url.as_str(),
            "--relay-cert-sha256",
            pin.as_str(),
        ])
        .arg("--output")
        .arg(&pair)
        .output()?;
    ensure!(
        provisioned.status.success(),
        "provisioning failed: {provisioned:?}"
    );

    let listen = StdTcpListener::bind("127.0.0.1:0")?.local_addr()?;
    // The status socket must be in a private directory.
    fs::set_permissions(directory.path(), fs::Permissions::from_mode(0o750))?;
    let status = directory.path().join("edge.sock");
    let mut command = Command::new(ADAPTER);
    command
        .arg("edge")
        .arg("--pair")
        .arg(pair.join("edge.json"))
        .arg("--listen")
        .arg(listen.to_string())
        .arg("--status-socket")
        .arg(&status);
    // SAFETY: getrlimit and setrlimit are async-signal-safe.
    unsafe {
        command.pre_exec(|| limit_descriptors(EDGE_DESCRIPTORS));
    }
    let mut edge = Adapter::spawn(command)?;
    edge.wait_for("relay session up", Duration::from_secs(15))
        .await?;
    let mut command = Command::new(ADAPTER);
    command
        .arg("home")
        .arg("--pair")
        .arg(pair.join("home.json"));
    let _home = Adapter::spawn(command)?;
    edge.wait_for("Home node connected through Link", Duration::from_secs(30))
        .await?;

    // Hold connections open until the edge has no descriptor left to accept
    // the next one.
    let mut held_clients = Vec::new();
    let mut held_backends = Vec::new();
    let refused = loop {
        let marker = u8::try_from(held_clients.len() + 1)?;
        ensure!(
            libc::rlim_t::from(marker) <= EDGE_DESCRIPTORS,
            "the edge accepted {} connections:\n{}",
            held_clients.len(),
            edge.log()
        );
        let mut client = TcpStream::connect(listen).await?;
        client.write_u8(marker).await?;
        match forwarded(&gateway, FORWARD_WAIT).await? {
            Some(backend) => {
                held_clients.push((marker, client));
                held_backends.push(backend);
            }
            None => break persistent_client(listen, marker, client),
        }
    };
    edge.wait_for(
        "Could not accept a room connection: Too many open files",
        Duration::from_secs(5),
    )
    .await?;
    // A status query at this point must not end the edge either.
    drop(UnixStream::connect(&status)?);
    edge.wait_for(
        "Could not accept a status connection: Too many open files",
        Duration::from_secs(5),
    )
    .await?;
    ensure!(
        held_backends.len() >= 2,
        "only {} held",
        held_backends.len()
    );

    // Connections the edge already carries keep working meanwhile.
    round_trip(&mut held_clients, &mut held_backends).await?;
    ensure!(edge.running()?, "the edge exited:\n{}", edge.log());

    // One connection ends, and the refused client gets through on the freed
    // descriptor. That leaves the edge full again.
    held_clients.pop();
    held_backends.pop();
    let (first_client, first_backend) = admitted(&gateway, refused).await?;

    // A further client is refused after that successful accept.
    let mut client = TcpStream::connect(listen).await?;
    client.write_u8(200).await?;
    let refused = persistent_client(listen, 200, client);
    ensure!(
        forwarded(&gateway, Duration::from_secs(1)).await?.is_none(),
        "the edge had a descriptor for client 200"
    );
    held_clients.pop();
    held_backends.pop();
    let (second_client, second_backend) = admitted(&gateway, refused).await?;

    held_clients.extend([first_client, second_client]);
    held_backends.extend([first_backend, second_backend]);
    round_trip(&mut held_clients, &mut held_backends).await?;

    let log = edge.log();
    // Failures within a minute of the first are not reported again.
    ensure!(
        log.matches("Could not accept a room connection").count() == 1,
        "{log}"
    );
    ensure!(edge.running()?, "the edge exited:\n{log}");

    drop(edge);
    relay.shutdown();
    Ok(())
}
