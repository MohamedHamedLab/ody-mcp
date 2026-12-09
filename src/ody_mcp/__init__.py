from .cli import main
from .server import build_server
from .version import application_version

__version__ = application_version()

__all__ = ["build_server", "main"]
