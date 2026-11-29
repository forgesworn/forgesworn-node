//! Boots the release archive twice on a disposable Linux CI runner.
use anyhow::{Result, ensure};
use link_relay::{RelayConfig, TlsMaterial};
use std::process::Command;

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
#[ignore = "requires sudo, systemd-nspawn and a native Linux release archive"]
async fn installed_units_reconnect_after_boot() -> Result<()> {
    let mut config = RelayConfig::default();
    let tls = TlsMaterial::self_signed(&config.hosts)?;
    let pin = tls.fingerprint();
    config.tls = Some(tls);
    let relay = link_relay::start(config).await?;
    let archive = std::env::var("ROOM_LINK_ARCHIVE")?;
    let status = Command::new("sudo")
        .args([
            "-n",
            "../tests/room-link-systemd.sh",
            &archive,
            &relay.url("127.0.0.1"),
            &pin,
        ])
        .status()?;
    ensure!(status.success(), "packaged service boot test failed");
    Ok(())
}
