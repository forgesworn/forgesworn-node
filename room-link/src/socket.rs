use std::fs;
use std::os::unix::fs::PermissionsExt;
use std::path::{Path, PathBuf};

use anyhow::{Result, ensure};
use tokio::net::UnixListener;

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
