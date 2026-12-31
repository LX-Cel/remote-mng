"""Remote development tools with shared sessions and durable jobs."""

from .identity import DISTRIBUTION

__version__ = "0.44.0"

if DISTRIBUTION:
    if DISTRIBUTION["core"]["version"] != __version__:
        raise RuntimeError("The release metadata does not match this runtime")
    __version__ = DISTRIBUTION["version"]
