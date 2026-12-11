"""Point d'entree : python -m ohana.world"""
import asyncio
import logging
import sys

from .. import config
from ..shared import log as logsetup
from ..shared.database import Database
from .server import WorldServer

BANNER = r"""
   ____  _                         __     __          _ _ _
  / __ \| |__   __ _ _ __   __ _   \ \   / /_ _ _ __ (_) | | __ _
 | |  | | '_ \ / _` | '_ \ / _` |   \ \ / / _` | '_ \| | | |/ _` |
 | |__| | | | | (_| | | | | (_| |    \ V / (_| | | | | | | | (_| |
  \____/|_| |_|\__,_|_| |_|\__,_|     \_/ \__,_|_| |_|_|_|_|\__,_|   py
                 Serveur de monde - WoW 1.12.1
"""


def main():
    cfg = config.load()
    logsetup.setup(cfg.get("log", {}).get("level", "INFO"))
    print("\x1b[93m" + BANNER + "\x1b[0m")
    log = logging.getLogger("world")
    if "world" not in cfg:
        log.error("Section [world] absente de config.toml (voir config.example.toml)")
        sys.exit(1)
    d = cfg["database"]
    realmd = Database(d["host"], d["port"], d["user"], d["password"], d["realmd"])
    world_db = Database(d["host"], d["port"], d["user"], d["password"], d.get("world", "classicmangos"))
    try:
        realmd.check()
        world_db.check()
    except Exception as e:
        log.error("Connexion a MariaDB impossible : %s", e)
        sys.exit(1)
    server = WorldServer(cfg, realmd, world_db)
    try:
        asyncio.run(server.serve())
    except KeyboardInterrupt:
        # asyncio.run a deja annule serve() : on remet le royaume hors ligne proprement
        asyncio.run(server.set_offline())
        log.info("Arret.")
    except OSError as e:
        log.error("Impossible d'ouvrir le port : %s", e)
        sys.exit(1)


if __name__ == "__main__":
    main()
