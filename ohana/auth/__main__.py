"""Point d'entree : python -m ohana.auth"""
import asyncio
import logging
import sys

from .. import config
from ..shared import log as logsetup
from ..shared.database import Database
from .server import AuthServer

BANNER = r"""
   ____  _                         __     __          _ _ _
  / __ \| |__   __ _ _ __   __ _   \ \   / /_ _ _ __ (_) | | __ _
 | |  | | '_ \ / _` | '_ \ / _` |   \ \ / / _` | '_ \| | | |/ _` |
 | |__| | | | | (_| | | | | (_| |    \ V / (_| | | | | | | | (_| |
  \____/|_| |_|\__,_|_| |_|\__,_|     \_/ \__,_|_| |_|_|_|_|\__,_|   py
            Serveur d'authentification - WoW 1.12.1
"""


def main():
    cfg = config.load()
    logsetup.setup(cfg.get("log", {}).get("level", "INFO"))
    print("\x1b[96m" + BANNER + "\x1b[0m")
    d = cfg["database"]
    db = Database(d["host"], d["port"], d["user"], d["password"], d["realmd"])
    try:
        db.check()
    except Exception as e:
        logging.getLogger("auth").error("Connexion a MariaDB impossible : %s", e)
        sys.exit(1)
    try:
        asyncio.run(AuthServer(cfg, db).serve())
    except KeyboardInterrupt:
        logging.getLogger("auth").info("Arret.")
    except OSError as e:
        logging.getLogger("auth").error("Impossible d'ouvrir le port : %s (le realmd de CMaNGOS tourne-t-il ?)", e)
        sys.exit(1)


if __name__ == "__main__":
    main()
