"""Source references as shown to visitors: no local file system paths."""

import re

# C:\\..., /home/..., \\\\server\\... - optionally behind a scheme such as file:// or skill://
_LOCAL_PATH = re.compile(r"^(?:[a-z][a-z0-9+.-]*://)?(?:/?[A-Za-z]:[\\/]|\\\\|/)")


def public_source(source_uri: str) -> str:
    """File name only for a local path (it would reveal user and folder names); everything else as is."""
    if not _LOCAL_PATH.match(source_uri):
        return source_uri
    return re.split(r"[\\/]", source_uri.rstrip("\\/"))[-1]
