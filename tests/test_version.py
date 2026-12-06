import importlib.metadata

import pytest

from ody_mcp import version
from ody_mcp.version import _FALLBACK_VERSION, application_version, build_identity


def test_application_version_matches_installed_distribution():
    assert application_version() == importlib.metadata.version("ody-mcp")


def test_application_version_falls_back_when_distribution_is_missing(monkeypatch):
    def missing(name: str) -> str:
        raise importlib.metadata.PackageNotFoundError(name)

    monkeypatch.setattr(version, "version", missing)

    assert application_version() == _FALLBACK_VERSION


def test_build_identity_is_none_without_environment(monkeypatch):
    monkeypatch.delenv("ODY_BUILD_ID", raising=False)
    monkeypatch.delenv("ODY_BUILD_COMMIT", raising=False)

    assert build_identity() is None


def test_build_identity_prefers_build_id(monkeypatch):
    monkeypatch.setenv("ODY_BUILD_ID", "build-123")
    monkeypatch.setenv("ODY_BUILD_COMMIT", "commit-456")

    assert build_identity() == "build-123"


def test_build_identity_uses_commit_when_build_id_absent(monkeypatch):
    monkeypatch.delenv("ODY_BUILD_ID", raising=False)
    monkeypatch.setenv("ODY_BUILD_COMMIT", "commit-456")

    assert build_identity() == "commit-456"


def test_build_identity_ignores_empty_values(monkeypatch):
    monkeypatch.setenv("ODY_BUILD_ID", "")
    monkeypatch.setenv("ODY_BUILD_COMMIT", "commit-456")

    assert build_identity() == "commit-456"


def test_package_version_remains_importable():
    from ody_mcp import __version__

    assert __version__ == application_version()


@pytest.mark.parametrize("value", ["", None])
def test_build_identity_rejects_blank_environment(monkeypatch, value):
    monkeypatch.delenv("ODY_BUILD_ID", raising=False)
    monkeypatch.delenv("ODY_BUILD_COMMIT", raising=False)

    if value is not None:
        monkeypatch.setenv("ODY_BUILD_ID", value)

    assert build_identity() is None
