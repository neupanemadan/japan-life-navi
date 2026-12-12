from pathlib import Path

import pytest
from pydantic import ValidationError

from app.crawl.sources import load_sources

REPO_ROOT = Path(__file__).resolve().parents[3]

VALID = """
sources:
  - url: https://www.isa.go.jp/test/a.html
    agency: Immigration Services Agency of Japan
    topic: visa
    lang: ja
    kind: html
    follow_pdfs: true
  - url: https://www.nenkin.go.jp/test/b.pdf
    agency: Japan Pension Service
    topic: pension
    lang: en
    kind: pdf
"""


def _write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "sources.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def test_loads_valid_file_with_defaults(tmp_path: Path) -> None:
    entries = load_sources(_write(tmp_path, VALID))
    assert [e.topic for e in entries] == ["visa", "pension"]
    assert entries[0].follow_pdfs is True
    assert entries[1].follow_pdfs is False
    assert all(e.enabled for e in entries)


def test_empty_file_gives_no_sources(tmp_path: Path) -> None:
    assert load_sources(_write(tmp_path, "")) == []


def test_repo_sources_file_is_valid() -> None:
    load_sources(REPO_ROOT / "data" / "sources.yaml")


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (("https://www.isa.go.jp/test/a.html", "https://example.com/a.html"), "allowlisted"),
        (("topic: visa", "topic: visas"), "topic"),
        (("lang: ja", "lang: fr"), "lang"),
        (("kind: html", "kind: doc"), "kind"),
        (("follow_pdfs: true", "follow_pdfs: true\n    secret: 1"), "Extra inputs"),
    ],
    ids=["domain", "topic", "lang", "kind", "unknown-field"],
)
def test_rejects_invalid(tmp_path: Path, change: tuple[str, str], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        load_sources(_write(tmp_path, VALID.replace(*change)))


def test_rejects_duplicate_urls(tmp_path: Path) -> None:
    text = VALID.replace("https://www.nenkin.go.jp/test/b.pdf", "https://www.isa.go.jp/test/a.html")
    text = text.replace("kind: pdf", "kind: html")
    with pytest.raises(ValidationError, match="duplicate"):
        load_sources(_write(tmp_path, text))


def test_pdf_cannot_follow_pdfs(tmp_path: Path) -> None:
    text = VALID.replace("kind: pdf", "kind: pdf\n    follow_pdfs: true")
    with pytest.raises(ValidationError, match="follow_pdfs"):
        load_sources(_write(tmp_path, text))
