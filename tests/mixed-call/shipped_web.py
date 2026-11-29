"""Stage the published KithMoot 0.1.195 web files for the isolated call fixture."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path
import re
import subprocess
from urllib.error import HTTPError, URLError
from urllib.request import urlopen

PUBLIC_APP = "https://kithmoot.forgesworn.dev/j/"
SERVICE_WORKER = "dac7dfe916d6f92fed03274b33a12a0bc4a8e20a129bb115b67d28ec310e4bb4"
# These generated files are served on demand, outside Workbox's precache.
ON_DEMAND = {
    "assets/600-cult-cutout-Cjh-z3Go.png", "assets/600-facepalm-DycPQhkX.png",
    "assets/600-laser-hmDDVMsG.png", "assets/600-moon-BlsDhgFn.png",
    "whats-new.json", "workbox-a81574c5.js",
}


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


def stage_web(destination, kithmoot_checkout):
    """Read the release inventory and fetch its published bytes before the fixture's whole-tree check."""
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=True)
    worker = public_file("sw.js")
    if sha256(worker).hexdigest() != SERVICE_WORKER:
        raise ValueError("The public /j/ service worker differs from 0.1.195. Supply the archived release with --shipped-web.")
    public_dir = subprocess.check_output([
        "git", "-C", str(kithmoot_checkout), "ls-tree", "-r", "-z", "--name-only",
        "v0.1.195:app/public",
    ]).decode().split("\0")
    paths = set(filter(None, public_dir)) | set(re.findall(r'\{url:"([^"]+)"', worker.decode())) | ON_DEMAND
    if len(paths) != 624 or any(
        not re.fullmatch(r"[\w./-]+", name, re.ASCII) or any(part in ("", ".", "..") for part in name.split("/"))
        for name in paths
    ):
        raise ValueError("Unexpected 0.1.195 public file inventory")
    (destination / "sw.js").write_bytes(worker)

    def fetch(name):
        output = destination / name
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(public_file(name))

    with ThreadPoolExecutor(max_workers=4) as pool:
        for _ in pool.map(fetch, sorted(paths)):
            pass
