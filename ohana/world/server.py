"""
Serveur de monde (l'equivalent de mangosd).

Au demarrage, il s'inscrit dans la table realmlist de la base realmd (comme mangosd) :
il apparait alors dans la liste des royaumes, "en ligne". A l'arret, il se marque "hors ligne".
"""
from __future__ import annotations

import asyncio
import logging
import time

from ..config import ROOT
from ..shared.database import Database
from .characters import CharacterDB
from .casting import AuraManager
from .combat import CombatManager
from .conditions import ConditionManager
from .creatures import CreatureManager
from .gamedata import GameData
from .items import ItemManager
from .loot import LootGenerator
from .quests import QuestManager
from .gameobjects import GameObjectManager
from .group_loot import GroupLoot
from .guilds import GuildManager
from .mail import MailManager
from .auction import AuctionManager
from .instances import InstanceManager
from .duel import DuelManager
from .battleground import BattleGroundManager
from .groups import GroupManager
from .trainers import TrainerData
from .session import WorldSession
from .world import World

log = logging.getLogger("world")

REALM_FLAG_OFFLINE = 0x02


class WorldServer:
    def __init__(self, cfg: dict, realmd: Database, world_db: Database):
        self.cfg = cfg
        self.wcfg = cfg["world"]
        self.realmd = realmd
        self.world_db = world_db
        self.chars = CharacterDB(ROOT / self.wcfg.get("characters_db", "data/characters.sqlite"))
        self.realm_id = int(self.wcfg.get("realm_id", 4))
        self.gamedata = GameData(self.wcfg.get("dbc_path", "C:/Servers/Vanilla/dbc"))
        self.started = time.monotonic()
        self.items = ItemManager(world_db, self.gamedata)
        self.world = World(self, float(self.wcfg.get("visibility_distance", 100)), CreatureManager(world_db))
        self.world.creatures.instanced_maps = self.gamedata.instanced_maps()     # etape 28
        self.combat = CombatManager(self)
        self.auras = AuraManager(self)
        self.loot = LootGenerator(world_db)
        self.quests = QuestManager(world_db)
        self.conditions = ConditionManager(world_db)
        self.trainers = TrainerData(self)
        self.groups = GroupManager(self)
        self.gameobjects = GameObjectManager(self)
        self.group_loot = GroupLoot(self)
        self.guilds = GuildManager(self)
        self.mail = MailManager(self)
        self.auctions = AuctionManager(self)
        self.instances = InstanceManager(self)
        self.duels = DuelManager(self)
        self.battlegrounds = BattleGroundManager(self)

    def uptime_ms(self) -> int:
        """Horloge du serveur en millisecondes (utilisee dans les paquets de mouvement)."""
        return int((time.monotonic() - self.started) * 1000)

    async def register_realm(self):
        w = self.wcfg
        await self.realmd.execute(
            "INSERT INTO realmlist (id, name, address, port, icon, realmflags, timezone, allowedSecurityLevel,"
            " population, realmbuilds) VALUES (%s, %s, %s, %s, %s, 0, %s, 0, 0, '5875 6005 6141')"
            " ON DUPLICATE KEY UPDATE name = VALUES(name), address = VALUES(address), port = VALUES(port),"
            " icon = VALUES(icon), timezone = VALUES(timezone), realmflags = realmflags & ~%s,"
            " realmbuilds = VALUES(realmbuilds)",
            (self.realm_id, w.get("realm_name", "Ohana Python"), w.get("address", "127.0.0.1"),
             int(w.get("port", 8095)), int(w.get("icon", 0)), int(w.get("timezone", 1)), REALM_FLAG_OFFLINE))
        log.info("Royaume %d « %s » inscrit et en ligne", self.realm_id, w.get("realm_name", "Ohana Python"))

    async def set_offline(self):
        await self.realmd.execute("UPDATE realmlist SET realmflags = realmflags | %s WHERE id = %s",
                                  (REALM_FLAG_OFFLINE, self.realm_id))

    async def update_realm_characters(self, account_id: int):
        """Nombre de personnages affiche dans la liste des royaumes."""
        n = await self.chars.count_for_account(account_id)
        await self.realmd.execute(
            "INSERT INTO realmcharacters (realmid, acctid, numchars) VALUES (%s, %s, %s)"
            " ON DUPLICATE KEY UPDATE numchars = VALUES(numchars)", (self.realm_id, account_id, n))

    async def handle_client(self, reader, writer):
        await WorldSession(self, reader, writer).run()

    async def serve(self):
        host = self.wcfg.get("bind", "0.0.0.0")
        port = int(self.wcfg.get("port", 8095))
        await self.world.creatures.load()
        await self.quests.load()
        await self.gameobjects.load()
        await self.guilds.load()
        await self.mail.load()
        await self.auctions.load()
        await self.instances.load()
        await self.battlegrounds.load()
        self.combat.start()
        server = await asyncio.start_server(self.handle_client, host, port)
        log.info("Serveur de monde a l'ecoute sur %s:%d", host, port)
        await self.register_realm()
        try:
            async with server:
                await server.serve_forever()
        finally:
            await self.set_offline()
            log.info("Royaume marque hors ligne")
