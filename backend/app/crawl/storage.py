"""Content-addressed storage for raw fetched bytes (local disk in dev, S3 in prod later).

Files are keyed by the SHA-256 of their bytes, so storing the same page twice is a no-op.
"""

import hashlib
import os
import tempfile
from pathlib import Path
from typing import Protocol


class RawStorage(Protocol):
    def put(self, data: bytes) -> str: ...

    def get(self, key: str) -> bytes: ...


class LocalStorage:
    def __init__(self, root: Path) -> None:
        self.root = root

    def _path(self, key: str) -> Path:
        if len(key) != 64 or any(c not in "0123456789abcdef" for c in key):
            raise ValueError(f"invalid storage key: {key!r}")
        return self.root / "raw" / key[:2] / key

    def put(self, data: bytes) -> str:
        key = hashlib.sha256(data).hexdigest()
        path = self._path(key)
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            # Write to a temp file then rename, so readers never see a partial file.
            fd, tmp = tempfile.mkstemp(dir=path.parent)
            with os.fdopen(fd, "wb") as f:
                f.write(data)
            Path(tmp).replace(path)
        return key

    def get(self, key: str) -> bytes:
        return self._path(key).read_bytes()
