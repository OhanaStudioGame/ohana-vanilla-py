"""Lecture de config.toml (a la racine du projet)."""
from __future__ import annotations

import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG_FILE = ROOT / "config.toml"
EXAMPLE_FILE = ROOT / "config.example.toml"


def load() -> dict:
    path = CONFIG_FILE if CONFIG_FILE.exists() else None
    if path is None:
        print("config.toml introuvable : copiez config.example.toml en config.toml et adaptez-le.", file=sys.stderr)
        sys.exit(1)
    with open(path, "rb") as f:
        return tomllib.load(f)
