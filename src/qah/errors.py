from __future__ import annotations

import re

CONTROL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]+")


class QahError(Exception):
    """A failure the user can act on. The message is one sentence and holds no secret."""


class SignedOut(QahError):
    """There is no usable session."""


class Unreachable(QahError):
    """The service gave no usable answer."""


def printable(text: object) -> str:
    """Text from the network, without the control characters that could drive a terminal."""
    return CONTROL_RE.sub(" ", str(text)).strip()
