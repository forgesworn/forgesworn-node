use std::path::Path;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Mutex};
use std::time::Duration;

use anyhow::{Result, ensure};
use link_endpoint::{FailReason, PathStatus, Session};
use serde::{Deserialize, Serialize};
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::UnixStream;
use tokio::sync::{OwnedSemaphorePermit, Semaphore};
use tokio::time::timeout;

use crate::pair::Role;
use crate::socket::{AcceptRetry, PrivateSocket};

const STATUS_TIMEOUT: Duration = Duration::from_secs(1);

pub struct Activity {
    role: Role,
    pub(crate) limit: u16,
    capacity: Arc<Semaphore>,
    peer: Mutex<Option<Arc<Session>>>,
    refused_capacity: AtomicU64,
    refused_no_peer: AtomicU64,
    setup_failures: AtomicU64,
    connect_failures: AtomicU64,
    last_connect_failure: Mutex<Option<FailReason>>,
}

#[derive(Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct Snapshot {
    pub role: Role,
    pub peer_connected: bool,
    pub active_streams: u16,
    pub max_streams: u16,
    pub refused_capacity: u64,
    pub refused_no_peer: u64,
    pub setup_failures: u64,
    // Absent from adapters built before these fields existed.
    #[serde(default)]
    pub connect_failures: u64,
    #[serde(default)]
    pub last_connect_failure: Option<String>,
}

impl Activity {
    pub fn new(role: Role, limit: u16) -> Self {
        Self {
            role,
            limit,
            capacity: Arc::new(Semaphore::new(usize::from(limit))),
            peer: Mutex::default(),
            refused_capacity: AtomicU64::default(),
            refused_no_peer: AtomicU64::default(),
            setup_failures: AtomicU64::default(),
            connect_failures: AtomicU64::default(),
            last_connect_failure: Mutex::default(),
        }
    }

    pub fn set_peer(&self, session: Option<Arc<Session>>) {
        *self.peer.lock().unwrap() = session;
    }

    pub fn connected_peer(&self) -> Option<Arc<Session>> {
        self.peer
            .lock()
            .unwrap()
            .clone()
            .filter(|s| !s.is_closed() && s.path().status == PathStatus::Relayed)
    }

    pub fn admit(&self) -> Option<OwnedSemaphorePermit> {
        self.capacity
            .clone()
            .try_acquire_owned()
            .map_err(|_| {
                self.refused_capacity.fetch_add(1, Ordering::Relaxed);
            })
            .ok()
    }

    pub fn record_no_peer(&self) {
        self.refused_no_peer.fetch_add(1, Ordering::Relaxed);
    }

    pub fn record_setup_failure(&self) {
        self.setup_failures.fetch_add(1, Ordering::Relaxed);
    }

    pub fn record_connect_failure(&self, reason: FailReason) {
        self.connect_failures.fetch_add(1, Ordering::Relaxed);
        *self.last_connect_failure.lock().unwrap() = Some(reason);
    }

    pub fn snapshot(&self) -> Snapshot {
        Snapshot {
            role: self.role,
            peer_connected: self.connected_peer().is_some(),
            active_streams: self.limit - self.capacity.available_permits() as u16,
            max_streams: self.limit,
            refused_capacity: self.refused_capacity.load(Ordering::Relaxed),
            refused_no_peer: self.refused_no_peer.load(Ordering::Relaxed),
            setup_failures: self.setup_failures.load(Ordering::Relaxed),
            connect_failures: self.connect_failures.load(Ordering::Relaxed),
            last_connect_failure: self
                .last_connect_failure
                .lock()
                .unwrap()
                .map(|reason| reason.to_string()),
        }
    }

    pub async fn serve(&self, socket: Option<PrivateSocket>) -> Result<()> {
        let Some(socket) = socket else {
            return std::future::pending().await;
        };
        let mut retry = AcceptRetry::new("status");
        loop {
            let mut client = match socket.listener.accept().await {
                Ok((client, _)) => client,
                Err(error) => {
                    retry.failed(error).await;
                    continue;
                }
            };
            let bytes = serde_json::to_vec(&self.snapshot())?;
            // A stalled local reader must never hold up forwarding.
            let _ = timeout(STATUS_TIMEOUT, client.write_all(&bytes)).await;
        }
    }
}

pub async fn read(path: &Path) -> Result<Snapshot> {
    let bytes = timeout(STATUS_TIMEOUT, async {
        let socket = UnixStream::connect(path).await?;
        let mut bytes = Vec::new();
        socket.take(2049).read_to_end(&mut bytes).await?;
        Ok::<_, std::io::Error>(bytes)
    })
    .await??;
    ensure!(bytes.len() <= 2048, "oversize adapter status");
    Ok(serde_json::from_slice(&bytes)?)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;
    use std::os::unix::fs::PermissionsExt;

    #[tokio::test]
    async fn status_socket_reports_live_capacity_and_closes_with_adapter() -> Result<()> {
        let dir = tempfile::tempdir()?;
        fs::set_permissions(dir.path(), fs::Permissions::from_mode(0o700))?;
        let path = dir.path().join("status.sock");
        let socket = PrivateSocket::bind(path.clone())?;
        let activity = Arc::new(Activity::new(Role::Home, 1));
        let serve = activity.clone();
        let task = tokio::spawn(async move { serve.serve(Some(socket)).await });
        let held = activity.admit().unwrap();
        assert!(activity.admit().is_none());
        activity.record_setup_failure();
        let snapshot = read(&path).await?;
        assert_eq!(snapshot.connect_failures, 0);
        assert_eq!(snapshot.last_connect_failure, None);
        activity.record_connect_failure(FailReason::Timeout);
        activity.record_connect_failure(FailReason::Relay);
        let failed = read(&path).await?;
        assert_eq!(failed.connect_failures, 2);
        assert_eq!(failed.last_connect_failure.as_deref(), Some("relay"));
        assert!(!snapshot.peer_connected);
        assert_eq!(snapshot.active_streams, 1);
        assert_eq!(snapshot.max_streams, 1);
        assert_eq!(snapshot.refused_capacity, 1);
        assert_eq!(snapshot.setup_failures, 1);
        drop(held);
        assert_eq!(read(&path).await?.active_streams, 0);
        task.abort();
        let _ = task.await;
        assert!(read(&path).await.is_err());
        assert!(!path.exists());
        Ok(())
    }
}
