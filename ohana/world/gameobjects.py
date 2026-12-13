"""
Les GameObjects (etape 20) : portes, coffres, chaises, plantes, filons, panneaux, feux de camp...

CE QUI LES DECRIT (base du monde)
  gameobject_template : type, modele (displayId), nom, taille, et 24 valeurs data0-data23 dont le sens depend
                        du type (coffre : data0 = serrure, data1 = butin ; chaise : data0 = places, data1 = hauteur...)
  gameobject          : les apparitions (position, ORIENTATION + quaternion de rotation, delai de reapparition)
  gameobject_addon    : etat de depart (porte ouverte ou fermee) et progression d'animation
  locales_gameobject  : les noms traduits (name_loc2 = francais)

COTE CLIENT
  Comme une creature : un bloc de creation (type 5, drapeaux UPDATEFLAG_ALL | HAS_POSITION, donc juste x, y, z,
  orientation) puis les champs GAMEOBJECT_* (modele, etat, rotation, type...). Le client demande ensuite le nom et
  les 24 valeurs avec CMSG_GAMEOBJECT_QUERY (et les garde dans son cache gameobjectcache.wdb).
  Guid : 0xF110 << 48 | entree << 24 | numero d'apparition.

S'EN SERVIR
  - CMSG_GAMEOBJ_USE (guid) : clic droit sur une porte, un levier, une chaise, un panneau, un coffre sans serrure...
  - les objets AVEC serrure (Lock.dbc) ne passent pas par la : le client lance lui-meme un sort a effet 33
    OPEN_LOCK sur l'objet (« Ouverture », « Cueillette », « Minage »...) ; a la fin de l'incantation, le serveur
    verifie la serrure (competence requise) et ouvre la fenetre de butin.
  - un coffre pille disparait (SMSG_DESTROY_OBJECT) et reapparait apres son delai (spawntimesecs).
  - les objets de quete (Recolte de Milly, coffres de quete...) ne scintillent et ne sont cliquables que pour les
    joueurs qui ont besoin de leur contenu : GAMEOBJECT_DYN_FLAGS = 1, calcule pour chaque joueur.
"""
from __future__ import annotations

import logging
import random
import struct
import time
from collections import defaultdict
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from ..shared.bytebuf import PacketReader, PacketWriter
from . import update_fields as F
from .creatures import LOCALE_INDEX
from .opcodes import Opcode
from .update import (UPDATEFLAG_ALL, UPDATEFLAG_HAS_POSITION, UPDATETYPE_CREATE_OBJECT, UpdateValues,
                     create_block, update_packets, values_update_packet)

if TYPE_CHECKING:
    from .session import WorldSession

log = logging.getLogger("world")

HIGHGUID_GAMEOBJECT = 0xF110
GO_DOOR, GO_BUTTON, GO_QUESTGIVER, GO_CHEST, GO_GENERIC, GO_TRAP, GO_CHAIR = 0, 1, 2, 3, 5, 6, 7
GO_SPELL_FOCUS, GO_TEXT, GO_GOOBER, GO_MAILBOX = 8, 9, 10, 19
GO_FLAGSTAND, GO_FLAGDROP = 24, 26
GO_STATE_ACTIVE, GO_STATE_READY = 0, 1
GO_FLAG_IN_USE, GO_FLAG_LOCKED, GO_FLAG_NO_INTERACT = 0x01, 0x02, 0x10
GO_DYNFLAG_ACTIVATE = 0x01
CELL_SIZE = 66.0
INTERACT_DISTANCE = 10.0
UNIT_STAND_STATE_SIT_LOW_CHAIR = 4
DEFAULT_RESPAWN = 300
# Lock.dbc : 8 cles ; type 1 = objet-cle (index = objet), type 2 = type de serrure (index) + competence requise
LOCK_KEY_ITEM, LOCK_KEY_SKILL = 1, 2
LOCK_SKILLS = {1: 633, 2: 182, 3: 186, 19: 356}   # crochetage, herboristerie, minage, peche
SPELL_FAILED_LOW_CASTLEVEL, SPELL_FAILED_CHEST_IN_USE, SPELL_FAILED_BAD_TARGETS = 0x2C, 0x15, 0x0A


def is_go_guid(guid: int) -> bool:
    return (guid >> 48) == HIGHGUID_GAMEOBJECT


@dataclass
class GameObject:
    spawn_id: int
    entry: int
    map: int
    x: float
    y: float
    z: float
    o: float
    rotation: tuple
    respawn_secs: tuple = (DEFAULT_RESPAWN, DEFAULT_RESPAWN)
    start_state: int = GO_STATE_READY
    anim: int = 100
    instance: int = 0                     # copie de donjon (etape 28)
    db_guid: int = 0                      # guid de la table gameobject pour une copie (etape 30)
    values: UpdateValues | None = field(default=None, repr=False)
    spawned: bool = True
    respawn_at: float = 0.0
    reset_at: float = 0.0                 # porte / bouton / goober : retour a l'etat de depart
    loot: object = None
    looter: int = 0                       # qui l'a ouvert (le butin lui revient)

    @property
    def guid(self) -> int:
        return (HIGHGUID_GAMEOBJECT << 48) | (self.entry << 24) | self.spawn_id

    @property
    def dead(self) -> bool:               # pour les fonctions communes avec les creatures (quetes, butin)
        return not self.spawned


class GameObjectManager:
    def __init__(self, server):
        self.server = server
        self.db = server.world_db
        self.templates: dict[int, dict] = {}
        self.by_guid: dict[int, GameObject] = {}
        self.grid: dict[tuple, list[GameObject]] = defaultdict(list)
        self.quest_items: dict[int, set[int]] = {}    # id de butin -> objets de quete qu'il peut contenir
        self.locks = None
        self.pending: set[int] = set()
        self.instance_spawns: dict[int, list[GameObject]] = defaultdict(list)                 # guids a surveiller : porte a refermer, objet a faire revenir

    # ------------------------------------------------------------------ chargement
    async def load(self):
        for t in await self.db.query("SELECT t.*, l.name_loc1, l.name_loc2, l.name_loc3, l.name_loc4, l.name_loc5,"
                                     " l.name_loc6, l.name_loc7 FROM gameobject_template t"
                                     " LEFT JOIN locales_gameobject l ON l.entry = t.entry"):
            self.templates[t["entry"]] = t
        addons = {}
        try:
            for a in await self.db.query("SELECT guid, animprogress, state FROM gameobject_addon"):
                addons[a["guid"]] = a
        except Exception:                                   # table absente dans certaines bases
            pass
        for r in await self.db.query("SELECT * FROM gameobject"):
            if r["id"] not in self.templates:
                continue
            lo = r.get("spawntimesecsmin", r.get("spawntimesecs", DEFAULT_RESPAWN))
            hi = r.get("spawntimesecsmax", lo)
            a = addons.get(r["guid"], {})
            go = GameObject(r["guid"], r["id"], r["map"], float(r["position_x"]), float(r["position_y"]),
                            float(r["position_z"]), float(r["orientation"]),
                            tuple(float(r["rotation%d" % i]) for i in range(4)), (abs(lo), abs(hi)),
                            a.get("state", r.get("state", GO_STATE_READY)), a.get("animprogress", 100))
            if lo < 0:                                      # temps negatif : apparait seulement sur script
                go.spawned = False
            if go.map in self.server.world.creatures.instanced_maps:
                self.instance_spawns[go.map].append(go)     # donjon : copie a chaque instance
                continue
            self.add(go)
        for r in await self.db.query("SELECT entry, item FROM gameobject_loot_template WHERE ChanceOrQuestChance < 0"):
            self.quest_items.setdefault(r["entry"], set()).add(r["item"])
        log.info("%d gameobjects (%d modeles) charges", len(self.by_guid), len(self.templates))

    @staticmethod
    def cell(map_id: int, x: float, y: float, instance: int = 0) -> tuple:
        return map_id, instance, int(x // CELL_SIZE), int(y // CELL_SIZE)

    def add(self, go: GameObject):
        self.by_guid[go.guid] = go
        self.grid[self.cell(go.map, go.x, go.y, go.instance)].append(go)

    def remove(self, go: GameObject):
        cell = self.grid.get(self.cell(go.map, go.x, go.y, go.instance))
        if cell and go in cell:
            cell.remove(go)
        self.by_guid.pop(go.guid, None)
        self.pending.discard(go.guid)

    def nearby(self, map_id: int, x: float, y: float, dist: float, instance: int = 0) -> list[GameObject]:
        _, _, cx, cy = self.cell(map_id, x, y, instance)
        r = int(dist // CELL_SIZE) + 1
        out = []
        for i in range(cx - r, cx + r + 1):
            for j in range(cy - r, cy + r + 1):
                for go in self.grid.get((map_id, instance, i, j), ()):
                    if go.spawned and (go.x - x) ** 2 + (go.y - y) ** 2 <= dist * dist:
                        out.append(go)
        return out

    # ------------------------------------------------------------------ champs
    def build_values(self, go: GameObject) -> UpdateValues:
        t = self.templates[go.entry]
        v = UpdateValues(F.GAMEOBJECT_END)
        v.set_uint64(F.OBJECT_FIELD_GUID, go.guid)
        v.set_uint32(F.OBJECT_FIELD_TYPE, F.TYPEMASK_OBJECT | F.TYPEMASK_GAMEOBJECT)
        v.set_uint32(F.OBJECT_FIELD_ENTRY, go.entry)
        v.set_float(F.OBJECT_FIELD_SCALE_X, float(t["size"]) or 1.0)
        v.set_uint32(F.GAMEOBJECT_DISPLAYID, t["displayId"])
        v.set_uint32(F.GAMEOBJECT_FLAGS, t["flags"])
        for i in range(4):
            v.set_float(F.GAMEOBJECT_ROTATION + i, go.rotation[i])
        v.set_uint32(F.GAMEOBJECT_STATE, go.start_state)
        v.set_float(F.GAMEOBJECT_POS_X, go.x)
        v.set_float(F.GAMEOBJECT_POS_Y, go.y)
        v.set_float(F.GAMEOBJECT_POS_Z, go.z)
        v.set_float(F.GAMEOBJECT_FACING, go.o)
        v.set_uint32(F.GAMEOBJECT_FACTION, t["faction"])
        v.set_uint32(F.GAMEOBJECT_TYPE_ID, t["type"])
        v.set_uint32(F.GAMEOBJECT_ANIMPROGRESS, go.anim)
        return v

    def for_quest(self, go: GameObject) -> set[int]:
        """Les objets de quete que ce coffre peut contenir (vide = coffre ordinaire)."""
        t = self.templates[go.entry]
        if t["type"] != GO_CHEST:
            return set()
        return self.quest_items.get(t["data1"], set())

    def dyn_flags_for(self, go: GameObject, s: "WorldSession") -> int:
        """Un objet de quete n'est activable que pour qui a besoin de son contenu (GameObject::ActivateToQuest)."""
        t = self.templates[go.entry]
        items = self.for_quest(go)
        if items:
            return GO_DYNFLAG_ACTIVATE if any(s.quests.needs_item(i) for i in items) else 0
        if t["type"] == GO_GOOBER and t["data1"]:                # goober lie a une quete (data1 = questId)
            return GO_DYNFLAG_ACTIVATE if s.quests.status(t["data1"]) == 3 else 0   # 3 = en cours
        return 0

    def create_block_for(self, go: GameObject, s: "WorldSession", now: int) -> bytes:
        if go.values is None:
            go.values = self.build_values(go)
        flags = self.dyn_flags_for(go, s)                      # propre a chaque joueur
        s.go_dyn_flags[go.guid] = flags
        go.values.set_uint32(F.GAMEOBJECT_DYN_FLAGS, flags)
        return create_block(go.guid, F.TYPEID_GAMEOBJECT, UPDATEFLAG_ALL | UPDATEFLAG_HAS_POSITION,
                            (go.x, go.y, go.z, go.o), now, go.values, update_type=UPDATETYPE_CREATE_OBJECT)

    # ------------------------------------------------------------------ visibilite
    async def update_visibility(self, s: "WorldSession"):
        p = s.player
        near = self.nearby(p.map, p.x, p.y, self.server.world.visibility, p.instance)
        near_guids = {go.guid for go in near}
        new = [go for go in near if go.guid not in s.visible_gos]
        gone = [g for g in s.visible_gos if g not in near_guids]
        if not new and not gone:
            return
        now = self.server.uptime_ms()
        blocks = [self.create_block_for(go, s, now) for go in new]
        s.visible_gos.update(go.guid for go in new)
        s.visible_gos.difference_update(gone)
        for g in gone:
            s.go_dyn_flags.pop(g, None)
        for packet in update_packets(blocks, gone):
            await s.send(Opcode.SMSG_UPDATE_OBJECT, packet)

    def viewers(self, go: GameObject) -> list["WorldSession"]:
        return [s for s in self.server.world.online() if go.guid in s.visible_gos]

    async def update_field(self, go: GameObject, fields: list[int]):
        for s in self.viewers(go):
            await s.send(Opcode.SMSG_UPDATE_OBJECT, values_update_packet(go.guid, go.values, fields))

    async def refresh_quest_flags(self, s: "WorldSession"):
        """Apres un changement de quete : les objets de quete visibles se (des)activent pour ce joueur."""
        for guid in list(s.visible_gos):
            go = self.by_guid.get(guid)
            if go is None or go.values is None:
                continue
            t = self.templates[go.entry]
            if not (self.for_quest(go) or (t["type"] == GO_GOOBER and t["data1"])):
                continue
            flags = self.dyn_flags_for(go, s)
            if s.go_dyn_flags.get(guid) == flags:
                continue
            s.go_dyn_flags[guid] = flags
            go.values.set_uint32(F.GAMEOBJECT_DYN_FLAGS, flags)
            await s.send(Opcode.SMSG_UPDATE_OBJECT, values_update_packet(go.guid, go.values, [F.GAMEOBJECT_DYN_FLAGS]))

    # ------------------------------------------------------------------ apparition / disparition
    async def despawn(self, go: GameObject):
        """Coffre pille, plante cueillie : l'objet disparait et reviendra apres son delai."""
        go.spawned, go.loot, go.looter = False, None, 0
        go.respawn_at = time.monotonic() + random.randint(min(go.respawn_secs), max(go.respawn_secs) or 1)
        self.pending.add(go.guid)
        for s in self.viewers(go):
            s.visible_gos.discard(go.guid)
            await s.send(Opcode.SMSG_DESTROY_OBJECT, struct.pack("<Q", go.guid))

    async def tick(self, now: float):
        for guid in list(self.pending):
            go = self.by_guid[guid]
            if not go.reset_at and go.spawned:
                self.pending.discard(guid)
                continue
            if go.reset_at and now >= go.reset_at:
                go.reset_at = 0
                if go.spawned and go.values is not None:
                    await self.set_state(go, go.start_state, in_use=False)
            if not go.spawned and go.respawn_at and now >= go.respawn_at:
                go.spawned, go.respawn_at, go.values = True, 0, None
                for s in self.server.world.online():
                    if s.player and (s.player.map, s.player.instance) == (go.map, go.instance) and \
                            (s.player.x - go.x) ** 2 + (s.player.y - go.y) ** 2 <= self.server.world.visibility ** 2:
                        await self.update_visibility(s)

    async def set_state(self, go: GameObject, state: int, in_use: bool):
        v = go.values
        v.set_uint32(F.GAMEOBJECT_STATE, state)
        flags = v.get(F.GAMEOBJECT_FLAGS)
        v.set_uint32(F.GAMEOBJECT_FLAGS, (flags | GO_FLAG_IN_USE) if in_use else (flags & ~GO_FLAG_IN_USE))
        await self.update_field(go, [F.GAMEOBJECT_STATE, F.GAMEOBJECT_FLAGS])

    # ------------------------------------------------------------------ paquets
    def localized_name(self, t: dict, locale: str) -> str:
        idx = LOCALE_INDEX.get(locale)
        return (idx and t.get("name_loc%d" % idx)) or t["name"] or ""

    async def handle_query(self, s: "WorldSession", p: PacketReader):
        entry = p.uint32()
        t = self.templates.get(entry)
        if t is None:
            await s.send(Opcode.SMSG_GAMEOBJECT_QUERY_RESPONSE, struct.pack("<I", entry | 0x80000000))
            return
        w = PacketWriter().uint32(entry).uint32(t["type"]).uint32(t["displayId"])
        w.cstring(self.localized_name(t, s.locale)).uint8(0).uint8(0).uint8(0).cstring(t.get("IconName") or "")
        for i in range(24):
            w.uint32(t["data%d" % i] & 0xFFFFFFFF)
        await s.send(Opcode.SMSG_GAMEOBJECT_QUERY_RESPONSE, w.data())

    async def handle_page_text_query(self, s: "WorldSession", p: PacketReader):
        """Panneaux, livres, plaques : le texte page par page (page_text + locales_page_text)."""
        page = p.uint32()
        idx = LOCALE_INDEX.get(s.locale)
        for _ in range(50):                                 # au cas ou une page boucle sur elle-meme
            if not page:
                break
            rows = await self.db.query("SELECT * FROM page_text WHERE entry = %s", (page,))
            text, nxt = "Page manquante.", 0
            if rows:
                text, nxt = rows[0]["text"] or "", rows[0]["next_page"]
                if idx:
                    try:
                        loc = await self.db.query("SELECT Text_loc%d AS t FROM locales_page_text WHERE entry = %%s" % idx,
                                                  (page,))
                        if loc and loc[0]["t"]:
                            text = loc[0]["t"]
                    except Exception:
                        pass
            await s.send(Opcode.SMSG_PAGE_TEXT_QUERY_RESPONSE, PacketWriter().uint32(page).cstring(text).uint32(nxt).data())
            page = nxt

    def usable(self, s: "WorldSession", guid: int) -> GameObject | None:
        go = self.by_guid.get(guid)
        if go is None or not go.spawned or guid not in s.visible_gos or s.dead:
            return None
        if self.for_quest(go) and not self.dyn_flags_for(go, s):     # objet de quete dont on n'a pas besoin
            return None
        pl = s.player
        if (go.x - pl.x) ** 2 + (go.y - pl.y) ** 2 + (go.z - pl.z) ** 2 > INTERACT_DISTANCE ** 2:
            return None
        return go

    async def handle_use(self, s: "WorldSession", p: PacketReader):
        """CMSG_GAMEOBJ_USE : GameObject::Use, selon le type."""
        guid = p.uint64()
        go = self.usable(s, guid)
        if go is None:
            return
        t = self.templates[go.entry]
        if go.values.get(F.GAMEOBJECT_FLAGS) & (GO_FLAG_IN_USE | GO_FLAG_NO_INTERACT) and t["type"] != GO_CHAIR:
            return
        from .mounts import dismount, is_mounted
        if is_mounted(s):
            await dismount(s)
        kind = t["type"]
        log.info("%s utilise %s (type %d)", s.player.name, self.localized_name(t, s.locale), kind)
        if kind in (GO_DOOR, GO_BUTTON):
            new = GO_STATE_ACTIVE if go.values.get(F.GAMEOBJECT_STATE) == GO_STATE_READY else GO_STATE_READY
            await self.set_state(go, new, in_use=False)
            close = t["data2"] // 1000 if kind == GO_DOOR else t["data1"] // 1000      # fermeture auto (ms)
            go.reset_at = time.monotonic() + close if close and new != go.start_state else 0
            if go.reset_at:
                self.pending.add(go.guid)
        elif kind == GO_QUESTGIVER:
            from .quests import send_prepared_quest
            if not await send_prepared_quest(s, guid, -go.entry):
                await s.send(Opcode.SMSG_GOSSIP_COMPLETE)
        elif kind == GO_CHEST:
            if t["data0"]:                                   # une serrure : le client aurait du lancer un sort
                return
            await self.open(s, go, 0)
        elif kind == GO_CHAIR:
            await self.sit(s, go, t)
        elif kind == GO_TEXT:
            await s.send(Opcode.SMSG_GAMEOBJECT_PAGETEXT, struct.pack("<Q", guid))
        elif kind == GO_GOOBER:
            await self.use_goober(s, go, t)
        elif kind in (GO_FLAGSTAND, GO_FLAGDROP):           # drapeaux du Goulet des Warsong (etape 30)
            await self.server.battlegrounds.use_flag(s, go)

    async def sit(self, s: "WorldSession", go: GameObject, t: dict):
        """Chaise : on s'installe sur la place la plus proche (data0 places, data1 hauteur)."""
        slots, height = max(1, t["data0"]), t["data1"]
        size = float(t["size"]) or 1.0
        import math
        best = (go.x, go.y)
        if slots > 1:                                       # places alignees, perpendiculaires a l'orientation
            width = size * 0.8
            first = -width * (slots - 1) / 2
            px, py = -math.sin(go.o), math.cos(go.o)
            spots = [(go.x + px * (first + i * width), go.y + py * (first + i * width)) for i in range(slots)]
            pl = s.player
            best = min(spots, key=lambda c: (c[0] - pl.x) ** 2 + (c[1] - pl.y) ** 2)
        await s.teleport_near(best[0], best[1], go.z, go.o)
        state = UNIT_STAND_STATE_SIT_LOW_CHAIR + height
        s.player.values.set_byte(F.UNIT_FIELD_BYTES_1, 0, state)
        await s.send(Opcode.SMSG_STANDSTATE_UPDATE, bytes([state]))
        await self.server.combat.update_player(s, [F.UNIT_FIELD_BYTES_1], [F.UNIT_FIELD_BYTES_1])

    async def use_goober(self, s: "WorldSession", go: GameObject, t: dict):
        """Goober : objet a usage unique (data0 serrure, data1 quete, data7 page, data10 sort...)."""
        quest, page, reset = t["data1"], t["data7"], t["data3"] // 1000
        await self.set_state(go, GO_STATE_ACTIVE, in_use=True)
        go.reset_at = time.monotonic() + (reset or 3)
        self.pending.add(go.guid)
        if page:
            await s.send(Opcode.SMSG_GAMEOBJECT_PAGETEXT, struct.pack("<Q", go.guid))
        if quest and s.quests.status(quest) != 3:            # la quete doit etre en cours
            return
        for m in self.server.groups.members_near(s, go):     # « Objet utilise : 1/1 »
            await m.quests.on_kill(-go.entry, go.guid)

    # ------------------------------------------------------------------ serrures et butin
    def check_lock(self, s: "WorldSession", go: GameObject, lock_type: int) -> int:
        """Lock.dbc : la competence requise pour ce type de serrure (herboristerie, minage, crochetage)."""
        t = self.templates[go.entry]
        lock_id = t["data0"] if t["type"] in (GO_CHEST, GO_DOOR, GO_GOOBER) else 0
        if not lock_id:
            return 0
        if self.locks is None:
            from ..shared.dbc import DBCFile
            self.locks = DBCFile(self.server.gamedata.path / "Lock.dbc")
        row = self.locks.get(lock_id)
        if row is None:
            return 0
        for i in range(8):
            kind, index, need = row[1 + i], row[9 + i], row[17 + i]
            if kind == LOCK_KEY_ITEM and index and s.quests.item_count(index):
                return 0
            if kind == LOCK_KEY_SKILL and index == lock_type:
                skill = LOCK_SKILLS.get(index)
                if skill and need:
                    have = next((sk[2] for sk in s.skills if sk[0] == skill), 0)
                    if have < need:
                        return SPELL_FAILED_LOW_CASTLEVEL
                return 0
        return 0

    async def open(self, s: "WorldSession", go: GameObject, lock_type: int):
        """Ouvrir un coffre (ou cueillir, miner) : le butin, puis la fenetre de butin."""
        from .loot import send_loot_window
        t = self.templates[go.entry]
        if go.loot is not None and go.looter and go.looter != s.player.guid:
            return                                            # quelqu'un d'autre est deja dessus
        if go.loot is None:
            go.loot = await self.server.loot.generate_from(s, "gameobject_loot_template", t["data1"],
                                                           t.get("mingold") or 0, t.get("maxgold") or 0)
            go.looter = s.player.guid
            go.loot.allowed = {s.player.guid}
            await self.gather_skill_up(s, go, lock_type)
        await self.set_state(go, GO_STATE_ACTIVE, in_use=True)
        await send_loot_window(s, go.guid, go.loot)

    async def gather_skill_up(self, s: "WorldSession", go: GameObject, lock_type: int):
        """Herboristerie / minage : +1 en general, de moins en moins souvent quand l'objet devient facile."""
        skill = LOCK_SKILLS.get(lock_type)
        if skill not in (182, 186):
            return
        i = next((k for k, sk in enumerate(s.skills) if sk[0] == skill), None)
        if i is None:
            return
        sk_id, step, value, maximum = s.skills[i]
        need = 0
        if self.locks is not None:
            row = self.locks.get(self.templates[go.entry]["data0"])
            need = next((row[17 + k] for k in range(8) if row and row[1 + k] == LOCK_KEY_SKILL and row[9 + k] == lock_type), 0)
        diff = value - need
        chance = 100 if diff < 25 else 50 if diff < 50 else 25 if diff < 100 else 0
        if value >= maximum or random.randint(1, 100) > chance:
            return
        s.skills[i] = (sk_id, step, value + 1, maximum)
        base = F.PLAYER_SKILL_INFO_1_1 + 3 * i
        s.player.values.set_uint32(base + 1, (value + 1) | (maximum << 16))
        await self.server.combat.update_player(s, [base + 1])

    async def on_loot_released(self, s: "WorldSession", go: GameObject):
        """Fenetre de butin fermee : coffre vide -> il disparait ; sinon il reste a celui qui l'a ouvert."""
        if go.loot is not None and go.loot.empty():
            await self.despawn(go)
        else:
            await self.set_state(go, go.start_state, in_use=False)
