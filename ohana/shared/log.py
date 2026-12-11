"""Journal colore dans la console (couleurs ANSI, gerees par Windows Terminal et le launcher)."""
from __future__ import annotations

import logging
import os
import sys

COLORS = {
    logging.DEBUG: "\x1b[90m",
    logging.INFO: "\x1b[0m",
    logging.WARNING: "\x1b[93m",
    logging.ERROR: "\x1b[91m",
    logging.CRITICAL: "\x1b[91;1m",
}


class _Formatter(logging.Formatter):
    def format(self, record):
        msg = super().format(record)
        return "%s%s\x1b[0m" % (COLORS.get(record.levelno, ""), msg)


def setup(level: str = "INFO") -> None:
    if os.name == "nt":
        os.system("")  # active les sequences ANSI dans l'ancienne console Windows
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(_Formatter("%(asctime)s %(name)-6s %(message)s", "%H:%M:%S"))
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(getattr(logging, level.upper(), logging.INFO))
