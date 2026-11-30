"""Build the shell test helper from source using Android's pinned API 35 system stubs."""
from base64 import b64decode
from hashlib import sha256
from pathlib import Path
from urllib.request import urlopen
from zipfile import ZipFile
import os
import subprocess

STUBS = "https://android.googlesource.com/platform/prebuilts/sdk/+/refs/tags/android-15.0.0_r1/35/system/android.jar?format=TEXT"
DIGEST = "ec648d55442d0a4b465c129ce124200a6ca7ce25351beacb96047739114058e4"


def build(directory):
    sdk = Path(os.getenv("ANDROID_HOME", Path.home() / "Library/Android/sdk"))
    public = sdk / "platforms/android-35/android.jar"
    dex = sdk / "build-tools/35.0.0/d8"
    if "ANDROID_35_SYSTEM_STUBS" in os.environ:
        stubs = Path(os.environ["ANDROID_35_SYSTEM_STUBS"])
    else:
        stubs = directory / "android35-system.jar"
        with urlopen(STUBS, timeout=60) as response:
            stubs.write_bytes(b64decode(response.read(), validate=True))
    if sha256(stubs.read_bytes()).hexdigest() != DIGEST:
        raise ValueError("Android 15 system API stubs differ from the pinned SDK")
    subprocess.run(["javac", "--release", "11", "-cp", str(stubs), "-d", str(directory),
                    str(Path(__file__).with_name("VoiceInput.java"))], check=True)
    subprocess.run([str(dex), "--min-api", "34", "--lib", str(public), "--output",
                    str(directory), str(directory / "VoiceInput.class")], check=True)
    archive = directory / "voice-input.jar"
    with ZipFile(archive, "w") as jar:
        jar.write(directory / "classes.dex", "classes.dex")
    return archive


if __name__ == "__main__":
    import sys
    build(Path(sys.argv[1]))
