"""Check the copied KithMoot bundle before executing anything from it."""

import hashlib
import json
from pathlib import Path
import stat
import sys


def verify(root, expected_digest, architecture):
    manifest_path = root / "release.json"
    manifest_info = manifest_path.lstat()
    if not stat.S_ISREG(manifest_info.st_mode) or manifest_info.st_size > 131072:
        raise ValueError("invalid release manifest")
    raw = manifest_path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != expected_digest:
        raise ValueError("release manifest SHA-256 does not match")
    manifest = json.loads(raw)
    platforms = {"amd64": "linux-x64", "arm64": "linux-arm64"}
    if (architecture not in platforms or manifest["platform"] != platforms[architecture]
            or manifest["v"] != 1 or manifest["name"] != "kithmoot-node"
            or manifest["distribution"] not in ("private-candidate", "public-release")):
        raise ValueError("expected a KithMoot node bundle for this Linux architecture")

    files = {}
    for path in root.rglob("*"):
        mode = path.lstat().st_mode
        if mode & 0o022 or not (stat.S_ISDIR(mode) or stat.S_ISREG(mode)):
            raise ValueError("release tree contains writable paths, links or special files")
        if stat.S_ISREG(mode) and path != manifest_path:
            files[path.relative_to(root).as_posix()] = path
    required = {"kithmoot-node", "runtime/bin/node", "lib/kithmoot-node.mjs", "bin/spry-node",
                "bin/wok-roomd", "licenses/NOTICE.txt", "licenses/Node-LICENSE.txt",
                "licenses/Spry-LICENSE.txt", "licenses/Shelter-LICENSE.txt"}
    entries = {entry["path"]: entry for entry in manifest["files"]}
    if (not required <= entries.keys() or entries.keys() != files.keys()
            or len(entries) != len(manifest["files"])):
        raise ValueError("incomplete bundle or unexpected files")
    for name, path in files.items():
        entry = entries[name]
        info = path.stat()
        if (info.st_size != entry["bytes"] or not 0 < info.st_size <= 536870912
                or bool(info.st_mode & 0o111) is not entry["executable"]):
            raise ValueError(f"release file size or mode mismatch in {name}")
        with path.open("rb") as file:
            if hashlib.file_digest(file, "sha256").hexdigest() != entry["sha256"]:
                raise ValueError(f"release file SHA-256 mismatch in {name}")


if __name__ == "__main__":
    try:
        verify(Path(sys.argv[1]), sys.argv[2], sys.argv[3])
    except (OSError, ValueError, TypeError, KeyError) as error:
        sys.exit(f"Invalid KithMoot node bundle: {error}")
