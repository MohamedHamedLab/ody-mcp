import os
from importlib.metadata import PackageNotFoundError, version

_DISTRIBUTION_NAME = "ody-mcp"

# Kept local so this module never imports the package (whose __init__ imports
# cli and server) and creates an import cycle.
_FALLBACK_VERSION = "0.1.0"


def application_version() -> str:
    """Return the installed Ody distribution version, or the package fallback."""
    try:
        return version(_DISTRIBUTION_NAME)
    except PackageNotFoundError:
        return _FALLBACK_VERSION


def build_identity() -> str | None:
    """Return an explicit build identifier from the environment, if configured."""
    for variable in ("ODY_BUILD_ID", "ODY_BUILD_COMMIT"):
        value = os.environ.get(variable)
        if value:
            return value
    return None
