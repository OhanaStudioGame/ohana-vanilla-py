"""
Les instances de donjons (etape 28).

UNE CARTE, PLUSIEURS COPIES
  Les Mortemines (carte 36), le Coeur du Magma (409)... sont des cartes « instanciees » : Map.dbc colonne 2 vaut
  1 (donjon) ou 2 (raid). Chaque groupe qui entre recoit SA copie de la carte, avec ses propres monstres :
  deux groupes ne se croisent jamais dans les Mortemines.
  Ici une instance = un numero. Les joueurs, creatures et objets ont un attribut `instance` (0 = le monde ouvert),
  et les grilles de visibilite sont rangees par (carte, instance, case) : on ne voit que sa propre copie.
  Au demarrage, les creatures et objets des cartes instanciees ne sont PAS places dans le monde : ce sont des
  modeles, copies (avec de nouveaux guids) a chaque creation d'instance.

A QUI APPARTIENT UNE INSTANCE
  - en groupe : au groupe (Group.instances[carte]) ; tous les membres arrivent dans la meme copie ;
  - seul : au joueur. S'il forme ensuite un groupe dont il est le chef, son instance passe au groupe
    (comme CMaNGOS : les liens du chef deviennent ceux du groupe).
  Un joueur qui se trouve dans une instance qui n'est plus la sienne (exclu du groupe, groupe dissous) a 60 secondes
  pour sortir : SMSG_RAID_GROUP_ONLY (delai, 0) affiche le compte a rebours, puis il est renvoye a son foyer.
  Une instance vide depuis `instance_unload_delay` secondes (30 min par defaut) est detruite : la prochaine
  entree recree des monstres tout neufs. CMSG_RESET_INSTANCES (« Reinitialiser toutes les instances »,
  clic droit sur son portrait) le fait tout de suite, si personne n'est a l'interieur :
  SMSG_INSTANCE_RESET (carte) ou SMSG_INSTANCE_RESET_FAILED (raison, carte).
  Simplification : pas de « sauvegarde de raid » d'une semaine, les raids se reinitialisent comme les donjons.

ENTRER : LES DECLENCHEURS DE ZONE
  Le client connait les zones de AreaTrigger.dbc (une sphere ou une boite) et envoie CMSG_AREATRIGGER (id)
  quand on y entre. La table du monde areatrigger_teleport dit ou ca mene (carte, x, y, z) et ce qu'il faut :
  niveau, objet, quete. Refus : SMSG_AREA_TRIGGER_MESSAGE (texte en jaune au milieu de l'ecran) ou
  SMSG_TRANSFER_ABORTED (instance pleine). Le voyage lui-meme est un « teleport lointain » (session.teleport_far) :
    SMSG_TRANSFER_PENDING (carte)            ecran de chargement
    SMSG_NEW_WORLD (carte, x, y, z, o)       le client charge la carte et oublie tous les objets
    MSG_MOVE_WORLDPORT_ACK  <-               « c'est charge » : on renvoie le joueur, ses objets, et le monde autour
"""
from __future__ import annotations

import dataclasses
import logging
import math
import struct
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from ..shared.bytebuf import PacketReader
from .opcodes import Opcode

if TYPE_CHECKING:
    from .session import WorldSession

log = logging.getLogger("world")

MAP_INSTANCE, MAP_RAID = 1, 2
MAX_DUNGEON_PLAYERS, MAX_RAID_PLAYERS = 5, 40
TRANSFER_ABORT_MAX_PLAYERS = 0x01
RESET_FAILED_PLAYERS_INSIDE = 0
KICK_DELAY = 60.0                       # secondes pour sortir d'une instance qui n'est plus la notre
ERR_RAID_GROUP_NONE = 0
TRIGGER_DELTA = 5.0                     # marge (metres) pour verifier qu'on est bien dans la zone


@dataclass
class Instance:
    id: int
    map: int
    owner: object                       # un Group, ou le guid d'un joueur seul
    players: set = field(default_factory=set)
    creatures: list = field(default_factory=list)
    gameobjects: list = field(default_factory=list)
    empty_since: float = 0.0


class InstanceManager:
    def __init__(self, server):
        self.server = server
        self.instances: dict[int, Instance] = {}
        self.solo: dict[tuple[int, int], int] = {}        # (joueur, carte) -> instance
        self.next_id = 1
        self.next_creature_low = 0
        self.next_go_low = 0
        self.kick_at: dict[int, float] = {}               # joueur -> heure du renvoi au foyer
        self.triggers: dict[int, dict] = {}
        self.unload_delay = float(server.wcfg.get("instance_unload_delay", 1800))

    async def load(self):
        cm, gm = self.server.world.creatures, self.server.gameobjects
        self.next_creature_low = max([c.spawn_id for c in cm.by_guid.values()]
                                     + [c.spawn_id for lst in cm.instance_spawns.values() for c in lst] + [0]) + 1
        self.next_go_low = max([g.spawn_id for g in gm.by_guid.values()]
                               + [g.spawn_id for lst in gm.instance_spawns.values() for g in lst] + [0]) + 1
        try:
            rows = await self.server.world_db.query("SELECT * FROM areatrigger_teleport")
        except Exception:
            rows = []
        self.triggers = {r["id"]: r for r in rows}
        log.info("%d cartes instanciees, %d declencheurs de teleportation, %d creatures modeles de donjon",
                 len(cm.instanced_maps), len(self.triggers), sum(len(v) for v in cm.instance_spawns.values()))

    # ------------------------------------------------------------------ creation / destruction
    def is_instanced(self, map_id: int) -> bool:
        """Un donjon ou un raid (les champs de bataille ont leurs propres instances, voir battleground.py)."""
        return self.server.gamedata.map_type(map_id) in (MAP_INSTANCE, MAP_RAID)

    def create(self, map_id: int, owner) -> Instance:
        inst = Instance(self.next_id, map_id, owner, empty_since=time.monotonic())
        self.next_id += 1
        cm, gm = self.server.world.creatures, self.server.gameobjects
        for tpl in cm.instance_spawns.get(map_id, ()):
            c = dataclasses.replace(tpl, spawn_id=self._creature_low(), instance=inst.id, db_guid=tpl.spawn_id,
                                    values=None)
            cm.add(c)
            inst.creatures.append(c)
        for tpl in gm.instance_spawns.get(map_id, ()):
            go = dataclasses.replace(tpl, spawn_id=self._go_low(), instance=inst.id, values=None, db_guid=tpl.spawn_id)
            gm.add(go)
            inst.gameobjects.append(go)
        self.instances[inst.id] = inst
        if isinstance(owner, int):
            self.solo[(owner, map_id)] = inst.id
        else:
            owner.instances[map_id] = inst.id
        log.info("Instance %d creee : %s (%d creatures, %d objets)", inst.id, self.server.gamedata.map_name(map_id),
                 len(inst.creatures), len(inst.gameobjects))
        return inst

    def _creature_low(self) -> int:
        low = self.next_creature_low
        self.next_creature_low = low + 1 if low < 0xFFFFFF else 1
        return low

    def _go_low(self) -> int:
        low = self.next_go_low
        self.next_go_low = low + 1 if low < 0xFFFFFF else 1
        return low

    def destroy(self, inst: Instance):
        cm, gm, combat = self.server.world.creatures, self.server.gameobjects, self.server.combat
        for c in inst.creatures:
            cm.remove(c)
            combat.active.discard(c.guid)
        for go in inst.gameobjects:
            gm.remove(go)
        self.instances.pop(inst.id, None)
        if isinstance(inst.owner, int):
            if self.solo.get((inst.owner, inst.map)) == inst.id:
                del self.solo[(inst.owner, inst.map)]
        elif inst.owner.instances.get(inst.map) == inst.id:
            del inst.owner.instances[inst.map]
        log.info("Instance %d detruite (%s)", inst.id, self.server.gamedata.map_name(inst.map))

    # ------------------------------------------------------------------ quelle instance pour qui
    def bound(self, s: "WorldSession", map_id: int) -> Instance | None:
        """L'instance de cette carte a laquelle le joueur a droit (sans en creer)."""
        me = s.player.guid
        g = self.server.groups.group_of(s)
        if g is None:
            return self.instances.get(self.solo.get((me, map_id), 0))
        inst = self.instances.get(g.instances.get(map_id, 0))
        if inst is not None:
            return inst
        # Le groupe n'a pas encore cette carte : l'instance « solo » du chef devient celle du groupe
        for guid in (g.leader, me):
            iid = self.solo.pop((guid, map_id), 0)
            inst = self.instances.get(iid)
            if inst is not None:
                inst.owner = g
                g.instances[map_id] = inst.id
                log.info("L'instance %d de %s passe au groupe de %s", inst.id,
                         self.server.gamedata.map_name(map_id), g.leader_name)
                return inst
        return None

    def instance_for(self, s: "WorldSession", map_id: int) -> Instance:
        inst = self.bound(s, map_id)
        if inst is None:
            g = self.server.groups.group_of(s)
            inst = self.create(map_id, g if g is not None else s.player.guid)
        return inst

    # ------------------------------------------------------------------ entrer / sortir
    async def can_enter(self, s: "WorldSession", map_id: int, inst: Instance | None) -> bool:
        gd = self.server.gamedata
        g = self.server.groups.group_of(s)
        if gd.map_type(map_id) == MAP_RAID and (g is None or not g.raid) and s.gmlevel == 0:
            await self.area_message(s, "Vous devez faire partie d'un groupe de raid pour entrer dans cette instance.")
            return False
        limit = MAX_RAID_PLAYERS if gd.map_type(map_id) == MAP_RAID else MAX_DUNGEON_PLAYERS
        if inst is not None and len(inst.players - {s.player.guid}) >= limit:
            await s.send(Opcode.SMSG_TRANSFER_ABORTED, struct.pack("<IBB", map_id, TRANSFER_ABORT_MAX_PLAYERS, 0))
            return False
        return True

    def on_enter(self, s: "WorldSession"):
        """Appele par world.add : le joueur est dans sa copie."""
        inst = self.instances.get(s.player.instance)
        if inst is not None:
            inst.players.add(s.player.guid)

    def on_leave(self, s: "WorldSession"):
        """Appele par world.remove (deconnexion, teleportation)."""
        inst = self.instances.get(s.player.instance)
        if inst is not None:
            inst.players.discard(s.player.guid)
            if not inst.players:
                inst.empty_since = time.monotonic()
        self.kick_at.pop(s.player.guid, None)

    async def login_instance(self, s: "WorldSession", saved_id: int) -> int:
        """Connexion dans un donjon : on retrouve sa copie si elle existe encore, sinon une nouvelle."""
        pl = s.player
        inst = self.instances.get(saved_id)
        if inst is None or inst.map != pl.map or self.bound(s, pl.map) is not inst:
            inst = self.instance_for(s, pl.map)
        return inst.id

    async def area_message(self, s: "WorldSession", text: str):
        data = text.encode() + b"\0"
        await s.send(Opcode.SMSG_AREA_TRIGGER_MESSAGE, struct.pack("<I", len(data)) + data)

    # ------------------------------------------------------------------ CMSG_AREATRIGGER
    async def handle_area_trigger(self, s: "WorldSession", p: PacketReader):
        trigger_id = p.uint32()
        pl = s.player
        if pl is None or s.dead or s.transfer is not None:
            return
        at = self.server.gamedata.area_trigger(trigger_id)
        if at is None or (not self.in_trigger(at, pl) and s.gmlevel == 0):
            log.debug("%s : declencheur %d hors de portee", pl.name, trigger_id)
            return
        if await self.server.battlegrounds.on_area_trigger(s, trigger_id):    # capture du drapeau, sortie
            return
        row = self.triggers.get(trigger_id)
        if row is None:                                 # declencheur de quete, d'auberge... pas une porte
            return
        await self.use_teleport(s, row)

    @staticmethod
    def in_trigger(at: dict, pl) -> bool:
        if at["map"] != pl.map:
            return False
        if at["radius"] > 0:
            return math.dist((pl.x, pl.y, pl.z), (at["x"], at["y"], at["z"])) <= at["radius"] + TRIGGER_DELTA
        # boite orientee : on ramene le joueur dans le repere de la boite
        dx, dy = pl.x - at["x"], pl.y - at["y"]
        c, sn = math.cos(-at["box_o"]), math.sin(-at["box_o"])
        rx, ry = dx * c - dy * sn, dx * sn + dy * c
        bl, bw, bh = at["box"]
        return abs(rx) <= bl / 2 + TRIGGER_DELTA and abs(ry) <= bw / 2 + TRIGGER_DELTA \
            and abs(pl.z - at["z"]) <= bh / 2 + TRIGGER_DELTA

    async def use_teleport(self, s: "WorldSession", row: dict, check: bool = True) -> bool:
        pl = s.player
        target = row["target_map"]
        if check and s.gmlevel == 0:
            # Les textes de la base (status_failed_text) sont en anglais : on n'en garde que celui des quetes
            failed = row.get("status_failed_text") or ""
            if pl.level < row["required_level"]:
                await self.area_message(s, "Vous devez être au moins de niveau %d pour entrer." % row["required_level"])
                return False
            for key in ("required_item", "required_item2"):
                item = row.get(key) or 0
                if item and s.quests.item_count(item) == 0:
                    await self.server.items.load_templates([item])
                    t = self.server.items.templates.get(item)
                    name = self.server.items.localized_name(t, s.locale) if t else "objet %d" % item
                    await self.area_message(s, "Il vous faut : %s." % name)
                    return False
            quest = row.get("required_quest_done") or 0
            if quest and not s.quests.rewarded(quest):
                await self.area_message(s, failed or "Vous devez d'abord terminer une quête.")
                return False
        return await self.teleport(s, target, row["target_position_x"], row["target_position_y"],
                                   row["target_position_z"], row["target_orientation"])

    async def teleport(self, s: "WorldSession", map_id: int, x: float, y: float, z: float, o: float) -> bool:
        """Teleportation vers n'importe quelle carte : choisit l'instance si la carte est instanciee."""
        pl = s.player
        instance = pl.instance if map_id == pl.map else 0      # meme carte : on reste dans sa copie
        if self.is_instanced(map_id) and map_id != pl.map:
            inst = self.bound(s, map_id)
            if not await self.can_enter(s, map_id, inst):
                return False
            if inst is None:
                inst = self.instance_for(s, map_id)
            instance = inst.id
        if map_id == pl.map and instance == pl.instance:
            await s.teleport_near(x, y, z, o)
        else:
            await s.teleport_far(map_id, x, y, z, o, instance)
        return True

    # ------------------------------------------------------------------ reinitialiser
    async def handle_reset_instances(self, s: "WorldSession", p: PacketReader):
        g = self.server.groups.group_of(s)
        if g is not None and g.leader != s.player.guid:
            return
        mine = [i for i in self.instances.values()
                if (i.owner is g if g is not None else i.owner == s.player.guid)]
        for inst in mine:
            if inst.players:
                await s.send(Opcode.SMSG_INSTANCE_RESET_FAILED, struct.pack("<II", RESET_FAILED_PLAYERS_INSIDE, inst.map))
                continue
            self.destroy(inst)
            members = self.server.groups.online_members(g) if g is not None else [s]
            for m in members:
                await m.send(Opcode.SMSG_INSTANCE_RESET, struct.pack("<I", inst.map))
            log.info("%s reinitialise %s", s.player.name, self.server.gamedata.map_name(inst.map))

    # ------------------------------------------------------------------ chaque seconde
    async def tick(self, now: float):
        t = time.monotonic()
        if t - getattr(self, "_last", 0.0) < 1.0:
            return
        self._last = t
        for inst in list(self.instances.values()):
            if not self.is_instanced(inst.map):            # champ de bataille : il gere sa fin lui-meme
                continue
            if not inst.players and t - inst.empty_since >= self.unload_delay:
                self.destroy(inst)
        # Joueurs dans une instance qui n'est plus la leur : 60 secondes, puis retour au foyer
        for s in self.server.world.online():
            pl = s.player
            if pl is None or not pl.instance or s.transfer is not None or not self.is_instanced(pl.map):
                continue
            inst = self.instances.get(pl.instance)
            allowed = inst is not None and (s.gmlevel > 0 or self.bound(s, pl.map) is inst)
            if allowed:
                if self.kick_at.pop(pl.guid, None) is not None:
                    await s.send(Opcode.SMSG_RAID_GROUP_ONLY, struct.pack("<II", 0, ERR_RAID_GROUP_NONE))
                continue
            when = self.kick_at.get(pl.guid)
            if when is None:
                self.kick_at[pl.guid] = t + KICK_DELAY
                await s.send(Opcode.SMSG_RAID_GROUP_ONLY, struct.pack("<II", int(KICK_DELAY * 1000), ERR_RAID_GROUP_NONE))
                log.info("%s n'a plus le droit d'etre dans l'instance %d : renvoi dans 60 s", pl.name, pl.instance)
            elif t >= when:
                self.kick_at.pop(pl.guid, None)
                bm, _zone, bx, by, bz = s.bind
                await self.teleport(s, bm, bx, by, bz, pl.o)
