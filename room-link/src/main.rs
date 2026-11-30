mod bridge;
mod pair;
mod socket;
mod status;

use std::net::SocketAddr;
use std::path::PathBuf;
use std::sync::Arc;

use anyhow::Result;
use clap::{Args, Parser, Subcommand};
use tokio::net::TcpListener;
use tokio::signal::unix::{SignalKind, signal};

use pair::{Pair, Relay, Role};

const DEFAULT_MAX_CONNECTIONS: u16 = 128;

#[derive(Parser)]
#[command(about = "Publish a managed KithMoot room gateway over a paired ForgeSworn Link")]
struct CommandLine {
    #[command(subcommand)]
    command: Command,
}

#[derive(Subcommand)]
enum Command {
    /// Create separate private home and edge credentials for one node.
    Provision {
        /// A new directory for home.json and edge.json.
        #[arg(long)]
        output: PathBuf,
        /// The operator-approved Link relay WSS URL.
        #[arg(long)]
        relay: String,
        /// Optional SHA-256 pin for the relay's TLS certificate, in hex.
        #[arg(long)]
        relay_cert_sha256: Option<String>,
    },
    /// Read the live aggregate counters from a local adapter.
    Status {
        #[arg(long)]
        status_socket: PathBuf,
    },
    /// Accept the home peer and publish its room gateway.
    Edge {
        #[command(flatten)]
        connection: Connection,
        /// The TCP address the room and TURN hostnames point to.
        #[arg(
            long,
            required_unless_present = "proxy_socket",
            conflicts_with = "proxy_socket"
        )]
        listen: Option<SocketAddr>,
        /// Private Unix socket for a trusted proxy that supplies the original PROXY header.
        #[arg(long)]
        proxy_socket: Option<PathBuf>,
    },
    /// Dial the edge peer and send its streams to the loopback room gateway.
    Home {
        #[command(flatten)]
        connection: Connection,
    },
}

#[derive(Args)]
struct Connection {
    /// This machine's private pairing file.
    #[arg(long)]
    pair: PathBuf,
    /// Optional operator-issued Link relay admission key file.
    #[arg(long)]
    relay_admission_key_file: Option<PathBuf>,
    /// Serve local aggregate counters on a Unix socket in a private directory.
    #[arg(long)]
    status_socket: Option<PathBuf>,
    /// Maximum concurrent forwarded connections. Use the same cap on the home and edge.
    #[arg(
        long,
        default_value_t = DEFAULT_MAX_CONNECTIONS,
        value_parser = clap::value_parser!(u16).range(1..=i64::from(bridge::MAX_CONNECTIONS))
    )]
    max_connections: u16,
}

impl Connection {
    fn activity(
        &self,
        role: Role,
    ) -> Result<(Arc<status::Activity>, Option<socket::PrivateSocket>)> {
        let activity = Arc::new(status::Activity::new(role, self.max_connections));
        let socket = self
            .status_socket
            .clone()
            .map(socket::PrivateSocket::bind)
            .transpose()?;
        Ok((activity, socket))
    }
}

/// Write Link's warnings and its relay connection attempts to stderr, so a
/// wrong certificate pin or a refused admission key is visible in the journal.
/// Every other target stays off: Link's path transitions log addresses.
fn log_link_diagnostics() {
    use tracing_subscriber::filter::{LevelFilter, Targets};
    use tracing_subscriber::prelude::*;

    let filter = Targets::new()
        .with_target("link_endpoint", LevelFilter::WARN)
        .with_target("link_endpoint::relay_client", LevelFilter::DEBUG);
    tracing_subscriber::registry()
        .with(
            tracing_subscriber::fmt::layer()
                .with_writer(std::io::stderr)
                .with_ansi(false)
                .without_time()
                .with_filter(filter),
        )
        .init();
}

#[tokio::main]
async fn main() -> Result<()> {
    log_link_diagnostics();
    let mut terminate = signal(SignalKind::terminate())?;
    let shutdown = async {
        tokio::select! {
            result = tokio::signal::ctrl_c() => result,
            _ = terminate.recv() => Ok(()),
        }
    };

    match CommandLine::parse().command {
        Command::Status { status_socket } => {
            println!(
                "{}",
                serde_json::to_string(&status::read(&status_socket).await?)?
            );
        }
        Command::Provision {
            output,
            relay,
            relay_cert_sha256,
        } => {
            Pair::provision(&output, Relay::new(relay, relay_cert_sha256)?)?;
            println!("Created private home.json and edge.json pairing files");
        }
        Command::Edge {
            connection,
            listen,
            proxy_socket,
        } => {
            let pair = Pair::load(&connection.pair, Role::Edge)?;
            let (activity, status_socket) = connection.activity(Role::Edge)?;
            let endpoint = pair
                .open(connection.relay_admission_key_file.as_deref())
                .await?;
            let ingress = if let Some(path) = proxy_socket {
                bridge::Ingress::ProxySocket(socket::PrivateSocket::bind(path)?)
            } else {
                bridge::Ingress::Tcp(
                    TcpListener::bind(listen.expect("one edge listener is required")).await?,
                )
            };
            let result = tokio::select! {
                result = bridge::edge(&endpoint, pair.peer(), ingress, activity.clone()) => result,
                result = activity.serve(status_socket) => result,
                result = shutdown => result.map_err(Into::into),
            };
            endpoint.close().await;
            result?;
        }
        Command::Home { connection } => {
            let pair = Pair::load(&connection.pair, Role::Home)?;
            let (activity, status_socket) = connection.activity(Role::Home)?;
            let card = pair.edge_card()?;
            let endpoint = pair
                .open(connection.relay_admission_key_file.as_deref())
                .await?;
            let result = tokio::select! {
                result = bridge::home(&endpoint, &card, bridge::ROOM_GATEWAY, activity.clone()) => result,
                result = activity.serve(status_socket) => result,
                result = shutdown => result.map_err(Into::into),
            };
            endpoint.close().await;
            result?;
        }
    }
    Ok(())
}
