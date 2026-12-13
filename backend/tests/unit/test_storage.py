import hashlib
from pathlib import Path

import pytest

from app.crawl.storage import LocalStorage


def test_put_and_get_by_hash(tmp_path: Path) -> None:
    storage = LocalStorage(tmp_path)
    data = "在留カード".encode()

    key = storage.put(data)

    assert key == hashlib.sha256(data).hexdigest()
    assert storage.get(key) == data
    assert (tmp_path / "raw" / key[:2] / key).is_file()


def test_same_bytes_stored_once(tmp_path: Path) -> None:
    storage = LocalStorage(tmp_path)
    assert storage.put(b"a") == storage.put(b"a")
    assert len(list((tmp_path / "raw").rglob("*"))) == 2  # one folder + one file


@pytest.mark.parametrize("key", ["../../etc/passwd", "abc", "Z" * 64])
def test_rejects_invalid_keys(tmp_path: Path, key: str) -> None:
    with pytest.raises(ValueError, match="invalid storage key"):
        LocalStorage(tmp_path).get(key)
