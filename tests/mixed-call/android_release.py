"""Verify the Android release or staged APK for the disposable Android 35 client."""
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import subprocess

RELEASES = Path(__file__).resolve().parent / "android-releases"
DEFAULT_RELEASE = "0.6.191"
# Public app identity independently verified on the digest-pinned 0.6.191 APK.
APPLICATION_ID = "dev.forgesworn.kithmoot"
SIGNER_SHA256 = "135bcabf715216d13b7a596c6f891c3220a7f90826ef8e75930d51b34506a2e9"


@dataclass(frozen=True)
class AndroidRelease:
    version: str
    version_code: int
    application_id: str
    apk_sha256: str
    signer_sha256: str

    @classmethod
    def read(cls, path):
        record = cls(**json.loads(path.read_text()))
        if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", record.version):
            raise ValueError("Invalid Android version")
        if type(record.version_code) is not int or record.version_code < 1:
            raise ValueError("Invalid Android version code")
        if not re.fullmatch(r"[0-9a-f]{64}", record.apk_sha256):
            raise ValueError("Expected a full Android APK SHA-256")
        if record.application_id != APPLICATION_ID or record.signer_sha256 != SIGNER_SHA256:
            raise ValueError("Expected the published KithMoot application ID and signer")
        return record


def build_tools():
    sdk = Path(os.environ.get("ANDROID_HOME") or os.environ.get("ANDROID_SDK_ROOT") or
               Path.home() / "Library/Android/sdk")
    versions = [path for path in (sdk / "build-tools").glob("*") if re.fullmatch(r"[0-9]+(?:\.[0-9]+)*", path.name)]
    for path in sorted(versions, key=lambda p: tuple(map(int, p.name.split("."))), reverse=True):
        if all(os.access(path / name, os.X_OK) for name in ("apksigner", "aapt")):
            return path
    raise RuntimeError("Android SDK Build Tools (apksigner and aapt) are required on the coordinator")


def verify_apk(apk, record):
    sdk = build_tools()
    signature = subprocess.check_output([sdk / "apksigner", "verify", "--min-sdk-version", "35",
                                         "--max-sdk-version", "35", "--verbose", "--print-certs", apk], text=True)
    signers = re.findall(r"^Signer #[0-9]+ certificate SHA-256 digest: ([a-fA-F0-9]+)$", signature, re.MULTILINE)
    if signers != [record.signer_sha256]:
        raise ValueError("Android APK signing certificate differs from the published signer")
    manifest = subprocess.check_output([sdk / "aapt", "dump", "badging", apk], text=True)
    package = re.search(r"^package: (.+)$", manifest, re.MULTILINE)
    fields = dict(re.findall(r"(\w+)='([^']*)'", package[1])) if package else {}
    if (fields.get("name"), fields.get("versionName"), fields.get("versionCode")) != (
            record.application_id, record.version, str(record.version_code)):
        raise ValueError("Android APK application ID or version differs from the selected record")
    if re.search(r"^application-debuggable\b", manifest, re.MULTILINE):
        raise ValueError("Expected a non-debuggable Android release APK")
