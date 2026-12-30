"""One version number for the package, the REST API and the MCP server."""

import tomllib
from pathlib import Path

from app import __version__
from app.config import Settings
from app.main import create_app
from app.mcp_server.server import build_mcp_server

PYPROJECT = Path(__file__).resolve().parents[2] / "pyproject.toml"


def test_versions_match() -> None:
    project = tomllib.loads(PYPROJECT.read_text())["project"]
    assert __version__ == project["version"]
    assert create_app(Settings(_env_file=None)).version == __version__
    settings = Settings(auth_enabled=False, _env_file=None)
    assert build_mcp_server(object(), settings).version == __version__
