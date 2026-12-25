from importlib.metadata import version

from typer.testing import CliRunner

from evaltrace import __version__
from evaltrace.cli import app


def test_cli_help() -> None:
    result = CliRunner().invoke(app, ["--help"])
    assert result.exit_code == 0, result.output


def test_sdk_version_matches_distribution() -> None:
    assert __version__ == version("evaltrace")
