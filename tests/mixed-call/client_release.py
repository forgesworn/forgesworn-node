"""Inputs for a published release or an explicitly staged signed client trial."""
from dataclasses import dataclass
import json
from pathlib import Path
import re


@dataclass(frozen=True)
class ClientRelease:
    version: str
    driver_commit: str
    desktop_sha256: str
    web_sha256: str
    worker_sha256: str
    web_files: int
    web_extras: list[str]

    @property
    def tag(self):
        return "v" + self.version

    @classmethod
    def read(cls, path):
        record = cls(**json.loads(path.read_text()))
        if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", record.version):
            raise ValueError("Invalid client version")
        if not re.fullmatch(r"[0-9a-f]{40}", record.driver_commit):
            raise ValueError("The driver must be a full Git commit")
        for value in (record.desktop_sha256, record.web_sha256, record.worker_sha256):
            if not re.fullmatch(r"[0-9a-f]{64}", value):
                raise ValueError("Each package, web and service worker pin must be a full SHA-256")
        if type(record.web_files) is not int or record.web_files < 2:
            raise ValueError("Invalid web inventory size")
        if not isinstance(record.web_extras, list) or not all(isinstance(p, str) for p in record.web_extras):
            raise ValueError("Invalid additional web files")
        return record


RELEASES = Path(__file__).resolve().parent / "client-releases"


def published_releases():
    """A new verified record becomes the default, even across a major/minor version change."""
    records = {}
    for file in RELEASES.glob("*.json"):
        release = ClientRelease.read(file)
        if file.stem != release.version:
            raise ValueError(f"Release filename and version differ in {file.name}")
        records[release.version] = release
    return dict(sorted(records.items(), key=lambda item: tuple(map(int, item[0].split(".")))))
