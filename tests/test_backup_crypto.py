"""Backup encryption keeps its archive format and keeps secrets off command lines."""
import os
from pathlib import Path
import pty
import re
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import termios
import time
import unittest


ROOT = Path(__file__).resolve().parents[1]
PASSPHRASE = "correct horse battery staple"
# Made by the previous shell implementation on OpenSSL 3.5.9 with fixed salts.
KNOWN_PLAINTEXT = b"ForgeSworn node backup known answer.\n"
KNOWN_CIPHERTEXT = bytes.fromhex("905a18caa5e05c14f719481fbe7e18e272fa5f7bfa7a90f2ef698bb77c3edfe31c2f91ec3c")
KNOWN_META = ("version=1\nsalt=0011223344556677\nmac_salt=8899aabbccddeeff\n"
              "hmac=a4f96ab54f5120e2b4ab1162a28c1f12baf95d8649c6df6b60c73de18f7b7ced\n")


def previous_derivation(salt, passphrase=PASSPHRASE):
    """Derive a key and IV exactly as the previous shell implementation did."""
    output = subprocess.run(
        ["openssl", "enc", "-aes-256-ctr", "-pbkdf2", "-iter", "600000", "-salt", "-S", salt, "-P",
         "-pass", "stdin"], input=passphrase + "\n", capture_output=True, text=True, check=True,
    ).stdout
    fields = dict(re.findall(r"^(key|iv)\s*=(\S+)$", output, re.MULTILINE))
    return fields["key"], fields["iv"]


def metadata(path):
    return dict(line.split("=", 1) for line in Path(f"{path}.meta").read_text().splitlines())


def without_backup_password():
    return {key: value for key, value in os.environ.items() if key != "FORGESWORN_BACKUP_PASSWORD"}


@unittest.skipUnless(shutil.which("openssl"), "requires the host's openssl command")
class BackupCryptoTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.dir = Path(directory.name)

    def crypto(self, command, source, destination, passphrase=PASSPHRASE):
        return subprocess.run(
            [sys.executable, ROOT / "bin/backup-crypto.py", command, source, destination],
            input=f"{passphrase}\n", capture_output=True, text=True,
        )

    def test_decrypts_an_archive_from_the_previous_implementation(self):
        archive = self.dir / "previous.tar.enc"
        archive.write_bytes(KNOWN_CIPHERTEXT)
        Path(f"{archive}.meta").write_text(KNOWN_META)

        result = self.crypto("decrypt", archive, self.dir / "bundle.tar")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.dir / "bundle.tar").read_bytes(), KNOWN_PLAINTEXT)

    def test_new_archives_match_the_previous_format_byte_for_byte(self):
        plain = self.dir / "bundle.tar"
        plain.write_bytes(os.urandom(300_000) + KNOWN_PLAINTEXT)
        archive = self.dir / "archive.enc"

        result = self.crypto("encrypt", plain, archive)

        self.assertEqual(result.returncode, 0, result.stderr)
        fields = metadata(archive)
        self.assertEqual(list(fields), ["version", "salt", "mac_salt", "hmac"])
        self.assertEqual(fields["version"], "1")
        key, iv = previous_derivation(fields["salt"])
        previous = subprocess.run(["openssl", "enc", "-aes-256-ctr", "-K", key, "-iv", iv, "-in", plain],
                                  capture_output=True, check=True).stdout
        self.assertEqual(archive.read_bytes(), previous)
        mac_key, _ = previous_derivation(fields["mac_salt"])
        digest = subprocess.run(["openssl", "dgst", "-sha256", "-hmac", mac_key, "-hex", archive],
                                capture_output=True, text=True, check=True).stdout.split()[-1]
        self.assertEqual(fields["hmac"], digest)
        restored = self.dir / "restored.tar"
        self.assertEqual(self.crypto("decrypt", archive, restored).returncode, 0)
        self.assertEqual(restored.read_bytes(), plain.read_bytes())

    def test_wrong_passphrase_or_altered_archive_is_refused_before_decryption(self):
        plain = self.dir / "bundle.tar"
        plain.write_bytes(KNOWN_PLAINTEXT)
        archive = self.dir / "archive.enc"
        self.assertEqual(self.crypto("encrypt", plain, archive).returncode, 0)
        restored = self.dir / "restored.tar"

        wrong = self.crypto("decrypt", archive, restored, passphrase="incorrect")
        altered = bytearray(archive.read_bytes())
        altered[3] ^= 1
        archive.write_bytes(altered)
        tampered = self.crypto("decrypt", archive, restored)

        for result in (wrong, tampered):
            self.assertEqual(result.returncode, 1)
            self.assertIn("Backup authentication failed. No state was changed.", result.stderr)
        self.assertFalse(restored.exists())

    def test_passphrase_and_derived_keys_stay_off_command_lines(self):
        shim = self.dir / "shim"
        shim.mkdir()
        log = self.dir / "argv.log"
        for name, real in (("openssl", shutil.which("openssl")), ("python3", sys.executable)):
            wrapper = shim / name
            wrapper.write_text(f'#!/bin/sh\nprintf "%s\\n" "$0 $*" >> "{log}"\nexec "{real}" "$@"\n')
            wrapper.chmod(0o755)
        plain = self.dir / "bundle.tar"
        plain.write_bytes(os.urandom(4096))
        environment = dict(os.environ, FORGESWORN_BACKUP_PASSWORD=PASSPHRASE,
                           PATH=f"{shim}{os.pathsep}{os.environ['PATH']}")

        subprocess.run(["sh", "-ec", 'ROOT=$1; . "$ROOT/bin/backup.sh"; backup_password confirm; '
                        'backup_encrypt "$2" "$3"; backup_verify "$3" "$4"',
                        "sh", ROOT, plain, self.dir / "archive.enc", self.dir / "restored.tar"],
                       env=environment, check=True)

        self.assertEqual((self.dir / "restored.tar").read_bytes(), plain.read_bytes())
        fields = metadata(self.dir / "archive.enc")
        secrets = [PASSPHRASE, *previous_derivation(fields["salt"]), previous_derivation(fields["mac_salt"])[0]]
        commands = log.read_text()
        self.assertIn("openssl enc", commands)
        self.assertIn("backup-crypto.py encrypt", commands)
        for secret in secrets:
            self.assertNotIn(secret.lower(), commands.lower())


class PassphrasePromptTest(unittest.TestCase):
    SCRIPT = 'ROOT=$1; . "$ROOT/bin/backup.sh"; backup_password {mode}; [ "$PASSWORD" = "$2" ] && echo accepted'

    def setUp(self):
        self.master, self.slave = pty.openpty()
        self.addCleanup(os.close, self.master)
        self.addCleanup(os.close, self.slave)

    def start(self, mode="confirm"):
        process = subprocess.Popen(["sh", "-ec", self.SCRIPT.format(mode=mode), "sh", ROOT, PASSPHRASE],
                                   stdin=self.slave, stdout=self.slave, stderr=self.slave,
                                   env=without_backup_password(),
                                   # A process group of its own, not a session: macOS revokes the
                                   # terminal when a session leader exits.
                                   preexec_fn=os.setpgrp)
        self.addCleanup(self.stop, process)
        return process

    def stop(self, process):
        if process.poll() is None:
            process.kill()
            self.finish(process)

    def read_until(self, marker):
        output, deadline = b"", time.monotonic() + 10
        while marker not in output:
            if time.monotonic() > deadline:
                self.fail(f"no {marker!r} in {output!r}")
            output += self.drain(0.1)
        return output

    def drain(self, wait):
        if not select.select([self.master], [], [], wait)[0]:
            return b""
        try:
            return os.read(self.master, 1024)
        except OSError:  # Linux reports EIO once no process holds the terminal.
            return b""

    def finish(self, process):
        # macOS holds an exiting process until its terminal output is read,
        # so keep reading while waiting.
        output, deadline = b"", time.monotonic() + 10
        while process.poll() is None:
            if time.monotonic() > deadline:
                self.fail(f"prompt did not finish: {output!r}")
            output += self.drain(0.1)
        while chunk := self.drain(0.2):
            output += chunk
        return output

    def echoing(self):
        return bool(termios.tcgetattr(self.slave)[3] & termios.ECHO)

    def converse(self, *answers):
        process = self.start()
        transcript = b""
        for answer in answers:
            transcript += self.read_until(b": ")
            os.write(self.master, answer.encode() + b"\n")
        return process, (transcript + self.finish(process)).decode()

    def test_terminal_passphrase_is_hidden_and_confirmed(self):
        process, transcript = self.converse(PASSPHRASE, PASSPHRASE)

        self.assertEqual(process.returncode, 0, transcript)
        self.assertIn("Repeat the backup passphrase: ", transcript)
        self.assertIn("accepted", transcript)
        self.assertNotIn(PASSPHRASE, transcript)
        self.assertTrue(self.echoing())

    def test_mismatched_confirmation_is_refused(self):
        process, transcript = self.converse(PASSPHRASE, "a typing mistake")

        self.assertNotEqual(process.returncode, 0)
        self.assertIn("The passphrases did not match.", transcript)
        self.assertNotIn("accepted", transcript)
        self.assertTrue(self.echoing())

    def test_restore_asks_once(self):
        process = self.start(mode="")
        self.read_until(b"Backup passphrase: ")
        os.write(self.master, PASSPHRASE.encode() + b"\n")
        transcript = self.finish(process).decode()

        self.assertEqual(process.returncode, 0, transcript)
        self.assertIn("accepted", transcript)
        self.assertNotIn("Repeat", transcript)

    def test_interrupted_prompt_restores_terminal_echo(self):
        process = self.start()
        self.read_until(b"Backup passphrase: ")
        self.assertFalse(self.echoing())

        os.killpg(process.pid, signal.SIGINT)
        self.finish(process)

        self.assertNotEqual(process.returncode, 0)
        self.assertTrue(self.echoing())

    def test_piped_passphrase_needs_no_confirmation(self):
        result = subprocess.run(["sh", "-ec", self.SCRIPT.format(mode="confirm"), "sh", ROOT, PASSPHRASE],
                                input=PASSPHRASE + "\n", capture_output=True, text=True,
                                env=without_backup_password())

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "accepted\n")


if __name__ == "__main__":
    unittest.main()
