mod bridge;
mod pair;

use std::net::SocketAddr;
use std::path::PathBuf;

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
    /// Accept the home peer and publish its room gateway on a TCP listener.
    Edge {
        #[command(flatten)]
        connection: Connection,
        /// The TCP address the room and TURN hostnames point to.
        #[arg(long)]
        listen: SocketAddr,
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
    /// Maximum concurrent forwarded connections. Use the same cap on the home and edge.
    #[arg(
        long,
        default_value_t = DEFAULT_MAX_CONNECTIONS,
        value_parser = clap::value_parser!(u16).range(1..=i64::from(bridge::MAX_CONNECTIONS))
    )]
    max_connections: u16,
}

#[tokio::main]
async fn main() -> Result<()> {
    let mut terminate = signal(SignalKind::terminate())?;
    let shutdown = async {
        tokio::select! {
            result = tokio::signal::ctrl_c() => result,
            _ = terminate.recv() => Ok(()),
        }
    };

    match CommandLine::parse().command {
        Command::Provision {
            output,
            relay,
            relay_cert_sha256,
        } => {
            Pair::provision(&output, Relay::new(relay, relay_cert_sha256)?)?;
            println!("Created private home.json and edge.json pairing files");
        }
        Command::Edge { connection, listen } => {
            let pair = Pair::load(&connection.pair, Role::Edge)?;
            let endpoint = pair
                .open(connection.relay_admission_key_file.as_deref())
                .await?;
            let listener = TcpListener::bind(listen).await?;
            let result = tokio::select! {
                result = bridge::edge(&endpoint, pair.peer(), listener, connection.max_connections) => result,
                result = shutdown => result.map_err(Into::into),
            };
            endpoint.close().await;
            result?;
        }
        Command::Home { connection } => {
            let pair = Pair::load(&connection.pair, Role::Home)?;
            let card = pair.edge_card()?;
            let endpoint = pair
                .open(connection.relay_admission_key_file.as_deref())
                .await?;
            let result = tokio::select! {
                result = bridge::home(&endpoint, &card, bridge::ROOM_GATEWAY, connection.max_connections) => result,
                result = shutdown => result.map_err(Into::into),
            };
            endpoint.close().await;
            result?;
        }
    }
    Ok(())
}
