use std::fs;
use std::io::{self, ErrorKind};
use std::os::unix::fs::PermissionsExt;
use std::path::{Path, PathBuf};
use std::time::Duration;

use anyhow::{Result, ensure};
use tokio::net::UnixListener;
use tokio::time::{Instant, sleep};

// After a failed accept, such as running out of file descriptors, try again
// this soon. Connections that end in the meantime free what accept needs.
const ACCEPT_RETRY_DELAY: Duration = Duration::from_millis(100);
// While accepts keep failing, report them no more often than this.
const ACCEPT_REPORT_INTERVAL: Duration = Duration::from_secs(60);

/// Handles failed accepts on a listener. A failed accept leaves the listener
/// usable, so it must not end the connections an adapter already carries.
pub struct AcceptRetry {
    connection: &'static str,
    last_report: Option<Instant>,
}

impl AcceptRetry {
    pub fn new(connection: &'static str) -> Self {
        Self {
            connection,
            last_report: None,
        }
    }

    /// Report the error if due, then wait before the next accept.
    pub async fn failed(&mut self, error: io::Error) {
        // That client left before it was accepted.
        if matches!(
            error.kind(),
            ErrorKind::ConnectionAborted | ErrorKind::ConnectionReset
        ) {
            return;
        }
        // Under pressure accepts can fail and succeed in turn.
        if self
            .last_report
            .is_none_or(|at| at.elapsed() >= ACCEPT_REPORT_INTERVAL)
        {
            eprintln!(
                "Could not accept a {} connection: {error}. Retrying.",
                self.connection
            );
            self.last_report = Some(Instant::now());
        }
        sleep(ACCEPT_RETRY_DELAY).await;
    }
}

pub struct PrivateSocket {
    pub(crate) listener: UnixListener,
    path: PathBuf,
}

impl PrivateSocket {
    pub fn bind(path: PathBuf) -> Result<Self> {
        let parent = path
            .parent()
            .filter(|parent| !parent.as_os_str().is_empty())
            .unwrap_or_else(|| Path::new("."));
        let directory = fs::metadata(parent)?;
        ensure!(
            directory.is_dir() && directory.permissions().mode() & 0o027 == 0,
            "the socket must be in a private directory (such as mode 0750)"
        );
        let socket = Self {
            listener: UnixListener::bind(&path)?,
            path,
        };
        fs::set_permissions(&socket.path, fs::Permissions::from_mode(0o660))?;
        Ok(socket)
    }
}

impl Drop for PrivateSocket {
    fn drop(&mut self) {
        let _ = fs::remove_file(&self.path);
    }
}
