"""Stage the published KithMoot web files for the isolated call fixture."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path
import re
import subprocess
from urllib.error import HTTPError, URLError
from urllib.request import urlopen

PUBLIC_APP = "https://kithmoot.forgesworn.dev/j/"


def public_file(name):
    for attempt in range(2):
        try:
            with urlopen(PUBLIC_APP + name, timeout=45) as response:
                return response.read()
        except HTTPError as error:
            if attempt or not 500 <= error.code < 600:
                raise
        except (URLError, TimeoutError):
            if attempt:
                raise


def stage_web(destination, kithmoot_checkout, release):
    """Read the release inventory and fetch its published bytes before the fixture's whole-tree check."""
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=True)
    worker = public_file("sw.js")
    if sha256(worker).hexdigest() != release.worker_sha256:
        raise ValueError(f"The public /j/ service worker differs from {release.version}. Supply the archived release with --shipped-web.")
    public_dir = subprocess.check_output([
        "git", "-C", str(kithmoot_checkout), "ls-tree", "-r", "-z", "--name-only",
        release.driver_commit + ":app/public",
    ]).decode().split("\0")
    paths = set(filter(None, public_dir)) | set(re.findall(r'\{url:"([^"]+)"', worker.decode())) | set(release.web_extras)
    if len(paths) + 1 != release.web_files or any(
        not re.fullmatch(r"[\w./-]+", name, re.ASCII) or any(part in ("", ".", "..") for part in name.split("/"))
        for name in paths
    ):
        raise ValueError(f"Unexpected {release.version} public file inventory")
    (destination / "sw.js").write_bytes(worker)

    def fetch(name):
        output = destination / name
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(public_file(name))

    with ThreadPoolExecutor(max_workers=4) as pool:
        for _ in pool.map(fetch, sorted(paths)):
            pass
