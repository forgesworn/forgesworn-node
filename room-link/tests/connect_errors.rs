//! The home adapter's log names why it cannot reach its edge.
use std::fs::OpenOptions;
use std::io::Write;
use std::os::unix::fs::OpenOptionsExt;
use std::path::Path;
use std::process::{Command, Stdio};
use std::time::Duration;

use anyhow::{Result, ensure};
use link_endpoint::RelayAdmissionKey;
use link_relay::{RelayAdmission, RelayConfig, TlsMaterial};

const ADAPTER: &str = env!("CARGO_BIN_EXE_forgesworn-room-link");
// Long enough for one five-second rendezvous timeout and a retry.
const OBSERVE: Duration = Duration::from_secs(8);

fn relay_config() -> Result<(RelayConfig, String)> {
    let mut config = RelayConfig::default();
    let tls = TlsMaterial::self_signed(&config.hosts)?;
    let pin = tls.fingerprint();
    config.tls = Some(tls);
    Ok((config, pin))
}

fn private_file(path: &Path, contents: &str) -> Result<()> {
    let mut file = OpenOptions::new()
        .write(true)
        .create_new(true)
        .mode(0o600)
        .open(path)?;
    file.write_all(contents.as_bytes())?;
    Ok(())
}

/// Run an unpaired home adapter briefly and return everything it logged.
async fn home_log(relay_url: &str, pin: &str, admission_key: Option<&str>) -> Result<String> {
    let directory = tempfile::tempdir()?;
    let pair = directory.path().join("pair");
    let provisioned = Command::new(ADAPTER)
        .args([
            "provision",
            "--relay",
            relay_url,
            "--relay-cert-sha256",
            pin,
        ])
        .arg("--output")
        .arg(&pair)
        .output()?;
    ensure!(
        provisioned.status.success(),
        "provisioning failed: {provisioned:?}"
    );
    let mut home = Command::new(ADAPTER);
    home.arg("home").arg("--pair").arg(pair.join("home.json"));
    if let Some(key) = admission_key {
        let path = directory.path().join("home.key");
        private_file(&path, key)?;
        home.arg("--relay-admission-key-file").arg(path);
    }
    let mut child = home.stdout(Stdio::piped()).stderr(Stdio::piped()).spawn()?;
    tokio::time::sleep(OBSERVE).await;
    child.kill()?;
    let output = child.wait_with_output()?;
    Ok(format!(
        "{}{}",
        String::from_utf8_lossy(&output.stdout),
        String::from_utf8_lossy(&output.stderr)
    ))
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn home_log_names_a_wrong_relay_certificate_pin() -> Result<()> {
    let (config, pin) = relay_config()?;
    let relay = link_relay::start(config).await?;
    let url = relay.url("127.0.0.1");

    let reachable = home_log(&url, &pin, None).await?;
    let wrong_pin = home_log(&url, &"0".repeat(64), None).await?;
    relay.shutdown();

    // Control: the relay accepts the adapter, so nothing is reported as failed.
    ensure!(reachable.contains("relay session up"), "{reachable}");
    ensure!(!reachable.contains("relay connect failed"), "{reachable}");
    ensure!(wrong_pin.contains("relay connect failed"), "{wrong_pin}");
    ensure!(
        wrong_pin.to_lowercase().contains("certificate"),
        "{wrong_pin}"
    );
    ensure!(
        wrong_pin
            .matches("Could not open a Link session to the room edge: timeout.")
            .count()
            == 1,
        "{wrong_pin}"
    );
    // Link's path transitions carry addresses and stay out of the log.
    ensure!(!wrong_pin.contains("path transition"), "{wrong_pin}");
    // The journal stores plain text.
    ensure!(!wrong_pin.contains('\x1b'), "{wrong_pin:?}");
    Ok(())
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn home_log_names_a_refused_relay_admission_key() -> Result<()> {
    let (config, pin) = relay_config()?;
    let admission = RelayAdmission::default();
    let granted = RelayAdmissionKey::from_hex(&"1".repeat(64)).expect("fixture key");
    admission.replace_keys(vec![granted])?;
    let relay = link_relay::start_with_admission(config, admission).await?;

    let refused = home_log(&relay.url("127.0.0.1"), &pin, Some(&"2".repeat(64))).await?;
    relay.shutdown();

    ensure!(refused.contains("relay admission refused"), "{refused}");
    ensure!(
        refused.contains("Could not open a Link session to the room edge:"),
        "{refused}"
    );
    Ok(())
}
