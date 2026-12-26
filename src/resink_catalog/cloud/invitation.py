"""The cloud preview is by invitation only, and off until an invitation is added.

Without an invitation the app and the command line show no cloud button, page or sentence, other than the one place
that takes the invited address (Settings, "I have an invitation", or `resink-catalog invitation <address>`), and they
open no connection to any cloud address. The installed app is the same for everyone: the invitation is a local file,
`invitation.json`, next to `device.json`.

The invited address serves both sign-in and sending. It must be https."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

from ..credentials import credentials_dir
from .http import CloudError

NO_INVITATION = "This app has no cloud invitation. Add the invited address with: resink-catalog invitation https://…"
HTTPS_ONLY = "Use the https address from your invitation."


class NotInvited(CloudError):
    def __init__(self) -> None:
        super().__init__(NO_INVITATION, status=404)


def invitation_file() -> Path:
    return credentials_dir() / "invitation.json"


def invited_address(path: Path | None = None) -> str | None:
    """The invited address, or None when there is no invitation (or the file is not one)."""
    try:
        data = json.loads((path or invitation_file()).read_text())
    except (OSError, ValueError):
        return None
    url = data.get("url") if isinstance(data, dict) else None
    try:
        return check_invited(url) if isinstance(url, str) else None
    except CloudError:
        return None


def require_invitation() -> str:
    url = invited_address()
    if url is None:
        raise NotInvited()
    return url


def check_invited(url: str) -> str:
    """An invited address is https, with a host, and nothing after the path."""
    u = urlsplit(url.strip())
    if u.scheme != "https" or not u.hostname or u.query or u.fragment or u.username or u.password:
        raise CloudError(HTTPS_ONLY, status=400)
    return f"https://{u.netloc}{u.path}".rstrip("/")


def save_invitation(url: str, path: Path | None = None) -> str:
    url = check_invited(url)
    path = path or invitation_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".invitation-")
    with os.fdopen(fd, "w") as f:
        json.dump({"url": url}, f, indent=2)
    os.replace(tmp, path)
    return url


def remove_invitation(path: Path | None = None) -> None:
    (path or invitation_file()).unlink(missing_ok=True)
