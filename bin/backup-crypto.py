#!/usr/bin/env python3
"""Encrypt and authenticate a node backup, or verify and decrypt one.

The passphrase is the first line of standard input. It reaches OpenSSL through
a private pipe, and the derived keys stay inside OpenSSL and this process, so
none of them appears on a command line.

The archive format is unchanged: headerless AES-256-CTR ciphertext, plus a
.meta file holding the PBKDF2 salts and an HMAC-SHA256 of the ciphertext.
OpenSSL writes and reads its salt header in every supported version only when
it chooses the salt itself, so the header is moved between the stream and the
.meta file here.
"""
import hmac
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

CIPHER = ("-aes-256-ctr", "-pbkdf2", "-iter", "600000", "-md", "sha256")
MAGIC = b"Salted__"
SALT = re.compile(r"[0-9a-f]{16}")
CHUNK = 1 << 20


class BackupError(Exception):
    pass


def openssl(passphrase, *args, **streams):
    # Keep the line within the pipe buffer, so writing it before OpenSSL
    # starts cannot block.
    if len(passphrase) >= 4096:
        raise BackupError("Use a backup passphrase shorter than 4096 bytes.")
    read, write = os.pipe()
    with os.fdopen(write, "wb") as pipe:
        pipe.write(passphrase + b"\n")
    try:
        return subprocess.Popen(["openssl", "enc", *CIPHER, *args, "-pass", f"fd:{read}"],
                                pass_fds=(read,), **streams)
    finally:
        os.close(read)


def mac_key(passphrase, salt):
    # Earlier releases passed the printed hexadecimal key text to
    # `openssl dgst -hmac`, so that text remains the HMAC key.
    with openssl(passphrase, "-salt", "-S", salt, "-P",
                 stdin=subprocess.DEVNULL, stdout=subprocess.PIPE) as process:
        output = process.stdout.read()
    match = re.search(rb"^key=([0-9A-Fa-f]{64})$", output, re.MULTILINE)
    if process.returncode or not match:
        raise BackupError("OpenSSL could not derive the backup authentication key.")
    return match[1]


def authenticator(passphrase, salt):
    return hmac.new(mac_key(passphrase, salt), digestmod="sha256")


def encrypt(passphrase, source, destination):
    mac_salt = os.urandom(8).hex()
    signer = authenticator(passphrase, mac_salt)
    try:
        with openssl(passphrase, "-salt", "-in", str(source),
                     stdin=subprocess.DEVNULL, stdout=subprocess.PIPE) as process:
            header = process.stdout.read(len(MAGIC) + 8)
            if len(header) != len(MAGIC) + 8 or not header.startswith(MAGIC):
                raise BackupError("OpenSSL did not return a salted ciphertext.")
            with destination.open("wb") as output:
                for chunk in iter(lambda: process.stdout.read(CHUNK), b""):
                    signer.update(chunk)
                    output.write(chunk)
        if process.returncode:
            raise BackupError("OpenSSL could not encrypt the backup.")
        Path(f"{destination}.meta").write_text(
            f"version=1\nsalt={header[len(MAGIC):].hex()}\nmac_salt={mac_salt}\nhmac={signer.hexdigest()}\n"
        )
    except BaseException:
        destination.unlink(missing_ok=True)
        raise


def metadata(source):
    fields = {}
    for line in Path(f"{source}.meta").read_text().splitlines():
        key, separator, value = line.partition("=")
        if separator:
            fields.setdefault(key, value)
    if not (SALT.fullmatch(fields.get("salt", "")) and SALT.fullmatch(fields.get("mac_salt", ""))
            and fields.get("hmac")):
        raise BackupError("The backup .meta file is incomplete.")
    return fields


def decrypt(passphrase, source, destination):
    fields = metadata(source)
    signer = authenticator(passphrase, fields["mac_salt"])
    with source.open("rb") as stream:
        for chunk in iter(lambda: stream.read(CHUNK), b""):
            signer.update(chunk)
    if not hmac.compare_digest(signer.hexdigest(), fields["hmac"]):
        raise BackupError("Backup authentication failed. No state was changed.")
    try:
        with source.open("rb") as stream, openssl(passphrase, "-d", "-out", str(destination),
                                                  stdin=subprocess.PIPE) as process:
            process.stdin.write(MAGIC + bytes.fromhex(fields["salt"]))
            shutil.copyfileobj(stream, process.stdin, CHUNK)
            process.stdin.close()
        if process.returncode:
            raise BackupError("OpenSSL could not decrypt the backup.")
    except BaseException:
        destination.unlink(missing_ok=True)
        raise


def main():
    if len(sys.argv) != 4 or sys.argv[1] not in {"encrypt", "decrypt"}:
        sys.exit("Usage: backup-crypto.py encrypt|decrypt SOURCE DESTINATION < passphrase")
    command, source, destination = sys.argv[1], Path(sys.argv[2]), Path(sys.argv[3])
    line = sys.stdin.buffer.readline()
    passphrase = line[:-1] if line.endswith(b"\n") else line
    try:
        if not passphrase:
            raise BackupError("A backup passphrase is required.")
        (encrypt if command == "encrypt" else decrypt)(passphrase, source, destination)
    except (BackupError, OSError, ValueError) as error:
        sys.exit(str(error))


if __name__ == "__main__":
    main()
