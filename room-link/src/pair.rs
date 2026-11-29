use std::fs::{self, DirBuilder, File, OpenOptions};
use std::io::Read;
use std::os::unix::fs::{DirBuilderExt, OpenOptionsExt, PermissionsExt};
use std::path::Path;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use anyhow::{Context, Result, ensure};
use link_endpoint::{
    Card, Endpoint, EndpointConfig, NodeId, RelayAdmissionKey, RelaySpec, TransportKey,
    VerifyContext,
};
use rand::{RngCore, rngs::OsRng};
use serde::{Deserialize, Serialize};
use zeroize::{Zeroize, Zeroizing};

const VERSION: u8 = 1;
const MAX_PAIR_BYTES: u64 = 8192;

#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Relay {
    url: String,
    cert_sha256: Option<String>,
}

impl Relay {
    pub fn new(url: String, cert_sha256: Option<String>) -> Result<Self> {
        let relay = Self { url, cert_sha256 };
        relay.spec()?;
        Ok(relay)
    }

    fn spec(&self) -> Result<RelaySpec> {
        ensure!(
            self.url.starts_with("wss://") && !self.url.contains(['@', '?']),
            "use a wss:// relay URL without user info or a query"
        );
        let spec = if let Some(pin) = &self.cert_sha256 {
            ensure!(
                pin.len() == 64 && pin.bytes().all(|byte| byte.is_ascii_hexdigit()),
                "the TLS pin must be 64 hexadecimal digits"
            );
            RelaySpec::pinned(&self.url, pin.to_ascii_lowercase())
        } else {
            RelaySpec::plain(&self.url)
        };
        spec.host()?;
        Ok(spec)
    }
}

#[derive(Clone, Copy, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Role {
    Edge,
    Home,
}

#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Enrolment {
    card: Vec<u8>,
    enrolled_at: u64,
}

#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Pair {
    version: u8,
    role: Role,
    relay: Relay,
    seed: [u8; 32],
    peer: [u8; 32],
    route_secret: [u8; 32],
    edge: Option<Enrolment>,
}

impl Drop for Pair {
    fn drop(&mut self) {
        self.seed.zeroize();
        self.route_secret.zeroize();
    }
}

impl Pair {
    pub fn provision(directory: &Path, relay: Relay) -> Result<()> {
        let home_key = TransportKey::generate();
        let edge_key = TransportKey::generate();
        let mut route_secret = Zeroizing::new([0; 32]);
        OsRng.fill_bytes(route_secret.as_mut());
        let now = SystemTime::now().duration_since(UNIX_EPOCH)?.as_secs();
        // A local enrolment pins the edge key. The card carries no routing hints.
        let card = Card::sign(&edge_key, now, now + 300, now, Vec::new());
        let home = Pair {
            version: VERSION,
            role: Role::Home,
            relay: Relay::new(relay.url.clone(), relay.cert_sha256.clone())?,
            seed: home_key.seed(),
            peer: *edge_key.node_id().as_bytes(),
            route_secret: *route_secret,
            edge: Some(Enrolment {
                card: card.as_bytes().to_vec(),
                enrolled_at: now,
            }),
        };
        let edge = Pair {
            version: VERSION,
            role: Role::Edge,
            relay,
            seed: edge_key.seed(),
            peer: *home_key.node_id().as_bytes(),
            route_secret: *route_secret,
            edge: None,
        };
        DirBuilder::new()
            .mode(0o700)
            .create(directory)
            .context("creating a new pairing directory")?;
        let home_file = directory.join("home.json");
        let edge_file = directory.join("edge.json");
        let saved = home.save(&home_file).and_then(|()| edge.save(&edge_file));
        if saved.is_err() {
            let _ = fs::remove_file(home_file);
            let _ = fs::remove_file(edge_file);
            let _ = fs::remove_dir(directory);
        }
        saved
    }

    fn save(&self, path: &Path) -> Result<()> {
        let file = OpenOptions::new()
            .write(true)
            .create_new(true)
            .mode(0o600)
            .open(path)?;
        serde_json::to_writer(&file, self)?;
        file.sync_all()?;
        Ok(())
    }

    pub fn load(path: &Path, role: Role) -> Result<Self> {
        let bytes =
            read_private_file(path, MAX_PAIR_BYTES).context("reading the private pairing file")?;
        let pair: Self =
            serde_json::from_slice(&bytes).map_err(|_| anyhow::anyhow!("invalid pairing file"))?;
        ensure!(pair.version == VERSION, "unsupported pairing file version");
        ensure!(
            pair.role == role && pair.edge.is_some() == (role == Role::Home),
            "this pairing file belongs to the other role"
        );
        Ok(pair)
    }

    pub fn peer(&self) -> NodeId {
        NodeId(self.peer)
    }

    pub fn edge_card(&self) -> Result<Card> {
        let edge = self.edge.as_ref().context("missing edge enrolment")?;
        // Restore the locally provisioned, pinned identity at enrolment time.
        // Each new Link connection still authenticates the live peer key.
        let card = Card::verify(
            &edge.card,
            &VerifyContext::new(edge.enrolled_at).expecting(self.peer()),
        )?;
        ensure!(
            card.hints.is_empty(),
            "an enrolled edge card must have no routing hints"
        );
        Ok(card)
    }

    pub async fn open(&self, admission_key: Option<&Path>) -> Result<Endpoint> {
        let mut relay = self.relay.spec()?;
        if let Some(path) = admission_key {
            let raw = read_private_file(path, 66).context("reading the relay admission key")?;
            let key = RelayAdmissionKey::from_hex(std::str::from_utf8(&raw)?.trim())
                .context("the relay admission key must be 64 hexadecimal digits")?;
            relay = relay.with_admission_key(key);
        }
        let key = TransportKey::from_seed(self.seed);
        ensure!(
            key.node_id() != self.peer(),
            "the peer must have a separate key"
        );
        let mut config = EndpointConfig::new(key);
        config.relays = vec![relay];
        config.paired_routes = Some([(self.peer(), Zeroizing::new(self.route_secret))].into());
        config.rendezvous_timeout = Duration::from_secs(5);
        Endpoint::open(config).await
    }
}

fn read_private_file(path: &Path, limit: u64) -> Result<Zeroizing<Vec<u8>>> {
    let file: File = OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
        .open(path)?;
    let metadata = file.metadata()?;
    ensure!(
        metadata.is_file() && metadata.permissions().mode() & 0o077 == 0,
        "credentials must be a private regular file"
    );
    let mut bytes = Zeroizing::new(Vec::new());
    file.take(limit + 1).read_to_end(&mut bytes)?;
    ensure!(bytes.len() as u64 <= limit, "credential file is too large");
    Ok(bytes)
}
