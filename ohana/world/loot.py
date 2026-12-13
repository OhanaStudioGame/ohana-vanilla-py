"""
Le butin (etape 11) : ce que laisse un monstre, et comment on le ramasse.

LES TABLES DE CMANGOS
  creature_template.LootId           -> quelle table de butin utiliser (souvent = Entry)
  creature_template.Min/MaxLootGold  -> l'argent (en pieces de cuivre)
  creature_loot_template             -> une ligne par objet possible :
      ChanceOrQuestChance  chance en % (negative = objet de quete, visible seulement avec la quete)
      groupid              0 = tire independamment ; sinon AU PLUS UN objet par groupe
      mincountOrRef        quantite minimale, ou si negatif : renvoi vers reference_loot_template
      maxcount             quantite maximale (ou nombre de tirages de la reference)
  reference_loot_template           -> listes partagees (« objets gris niveau 1-5 », ...)

LES PAQUETS
  CMSG_LOOT (guid)                 clic droit sur le corps
  SMSG_LOOT_RESPONSE               guid, type (1 = corps), argent, nb d'objets,
                                   puis par objet : case, objet, quantite, modele, 0, propriete, type de case
  CMSG_LOOT_MONEY                  on prend l'argent       -> SMSG_LOOT_CLEAR_MONEY
  CMSG_AUTOSTORE_LOOT_ITEM (case)  on prend un objet       -> SMSG_LOOT_REMOVED (case) + l'objet dans le sac
  CMSG_LOOT_RELEASE (guid)         on ferme la fenetre     -> SMSG_LOOT_RELEASE_RESPONSE
Le corps « scintille » grace au drapeau UNIT_DYNFLAG_LOOTABLE dans UNIT_DYNAMIC_FLAGS.

Les objets de quete (chance negative) ne tombent que si le joueur en a encore besoin.
En groupe (etapes 19 et 21) : qui voit quoi depend de la methode de butin, voir group_loot.py.
Simplification : pas de conditions.
"""
from __future__ import annotations

import logging
import random
import struct
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from ..shared.bytebuf import PacketReader
from . import update_fields as F
from .opcodes import Opcode

if TYPE_CHECKING:
    from .creatures import Creature
    from .session import WorldSession

log = logging.getLogger("world")

UNIT_DYNFLAG_LOOTABLE = 0x01
CLIENT_LOOT_CORPSE = 1
LOOT_SLOT_NORMAL = 0
MAX_LOOT_ITEMS = 16
LOOT_DISTANCE = 10.0


@dataclass
class LootItem:
    slot: int
    entry: int
    count: int
    taken: bool = False
    quality: int = 0                             # en groupe : compare au seuil (etape 21)
    free: bool = False                           # jet ou tout le monde a passe : objet libre
    winner: int = 0                              # gagnant du jet dont les sacs etaient pleins


@dataclass
class Loot:
    owner: int                                   # guid du joueur qui a le droit de piller
    gold: int = 0
    items: list[LootItem] = field(default_factory=list)
    allowed: set = field(default_factory=set)    # en groupe : tous ceux qui peuvent piller (« chacun pour soi »)
    method: int | None = None                    # methode de butin du groupe (None = seul)
    threshold: int = 2                           # seuil de qualite des jets de des
    looter: int = 0                              # a qui c'est le tour
    master: int = 0                              # maitre du butin
    released: bool = False                       # celui dont c'etait le tour a referme la fenetre
    checked: bool = False                        # les jets ont ete lances (premiere ouverture)

    def empty(self) -> bool:
        return not self.gold and all(i.taken for i in self.items)


# ---------------------------------------------------------------------- le tirage
class LootGenerator:
    def __init__(self, world_db):
        self.db = world_db
        self.cache: dict[tuple[str, int], list[dict]] = {}

    async def rows(self, table: str, entry: int) -> list[dict]:
        key = (table, entry)
        if key not in self.cache:
            self.cache[key] = await self.db.query(
                "SELECT item, ChanceOrQuestChance, groupid, mincountOrRef, maxcount, condition_id"
                " FROM %s WHERE entry = %%s" % table, (entry,))
        return self.cache[key]

    async def process(self, table: str, entry: int, out: list[tuple[int, int]], depth: int = 0, needs=None):
        """Comme LootTemplate::Process : d'abord les lignes sans groupe, puis un tirage par groupe."""
        if depth > 5:                                         # securite contre les references en boucle
            return
        groups: dict[int, list[dict]] = {}
        for r in await self.rows(table, entry):
            chance = float(r["ChanceOrQuestChance"])
            if r["condition_id"]:                             # conditions : pas encore
                continue
            if chance < 0:
                # Objet de quete : seulement si le joueur en a encore besoin (chance = -valeur)
                if needs and r["mincountOrRef"] >= 0 and needs(r["item"]) and random.uniform(0, 100) < -chance:
                    await self.add(r, out, depth, needs)
                continue
            if r["groupid"]:
                groups.setdefault(r["groupid"], []).append(r)
            elif chance >= 100 or random.uniform(0, 100) < chance:
                await self.add(r, out, depth, needs)
        for rows in groups.values():
            picked = self.roll_group(rows)
            if picked:
                await self.add(picked, out, depth, needs)

    @staticmethod
    def roll_group(rows: list[dict]) -> dict | None:
        """Un groupe donne AU PLUS un objet : d'abord ceux qui ont une chance precise (on les cumule),
        sinon un objet au hasard parmi ceux a chance 0 (« equiprobables »)."""
        explicit = [r for r in rows if float(r["ChanceOrQuestChance"]) > 0]
        equal = [r for r in rows if float(r["ChanceOrQuestChance"]) == 0]
        random.shuffle(explicit)
        roll = random.uniform(0, 100)
        for r in explicit:
            roll -= float(r["ChanceOrQuestChance"])
            if roll < 0:
                return r
        return random.choice(equal) if equal else None

    async def add(self, r: dict, out: list[tuple[int, int]], depth: int, needs=None):
        if r["mincountOrRef"] < 0:                             # renvoi vers une liste partagee
            for _ in range(max(1, r["maxcount"])):
                await self.process("reference_loot_template", -r["mincountOrRef"], out, depth + 1, needs)
        else:
            out.append((r["item"], random.randint(r["mincountOrRef"], max(r["mincountOrRef"], r["maxcount"]))))

    async def generate(self, s: "WorldSession", t: dict, owner: int) -> Loot:
        loot = await self.generate_from(s, "creature_loot_template", t["LootId"], t["MinLootGold"], t["MaxLootGold"])
        loot.owner = owner
        return loot

    async def generate_from(self, s: "WorldSession", table: str, loot_id: int, lo: int, hi: int) -> Loot:
        """Un butin tire d'une table (creature_loot_template, gameobject_loot_template...) pour le joueur `s`."""
        loot = Loot(s.player.guid)
        if hi:
            loot.gold = random.randint(min(lo, hi), hi)
        items: list[tuple[int, int]] = []
        if loot_id:
            await self.process(table, loot_id, items, needs=s.quests.needs_item)
        mgr = s.server.items
        await mgr.load_templates(e for e, _ in items)
        items = [(e, n) for e, n in items if e in mgr.templates][:MAX_LOOT_ITEMS]
        loot.items = [LootItem(i, e, n) for i, (e, n) in enumerate(items)]
        return loot


# ---------------------------------------------------------------------- creature morte
async def on_creature_death(s: "WorldSession", c: "Creature", near: list | None = None):
    """Appele par le combat quand une creature meurt : on tire le butin du joueur `s` (ou de son groupe)."""
    t = s.server.world.creatures.templates[c.entry]
    near = near or [s]
    owner, allowed = s.server.groups.loot_owners(s, near)
    owner_s = next((m for m in near if m.player.guid == owner), s)
    c.loot = await s.server.loot.generate(owner_s, t, owner)
    c.loot.allowed = allowed
    s.server.group_loot.setup(s, c.loot, near)              # methode du groupe, tour, maitre
    if not c.loot.empty():
        await set_lootable(s, c, True)
        log.info("Butin de %s : %d pc, %s", c.entry, c.loot.gold, [(i.entry, i.count) for i in c.loot.items])


async def set_lootable(s: "WorldSession", c: "Creature", on: bool):
    flags = c.values.get(F.UNIT_DYNAMIC_FLAGS)
    c.values.set_uint32(F.UNIT_DYNAMIC_FLAGS, (flags | UNIT_DYNFLAG_LOOTABLE) if on else (flags & ~UNIT_DYNFLAG_LOOTABLE))
    await s.server.combat.update_creature(c, [F.UNIT_DYNAMIC_FLAGS])


# ---------------------------------------------------------------------- paquets du client
def lootable_creature(s: "WorldSession", guid: int):
    from .gameobjects import is_go_guid
    if is_go_guid(guid):                                  # coffre, plante, filon (etape 20)
        go = s.server.gameobjects.by_guid.get(guid)
        if go is None or not go.spawned or go.loot is None or s.player.guid not in go.loot.allowed:
            return None
        pl = s.player
        return go if (go.x - pl.x) ** 2 + (go.y - pl.y) ** 2 + (go.z - pl.z) ** 2 <= 100 else None
    c = s.server.world.creatures.by_guid.get(guid)
    if c is None or not c.dead or getattr(c, "loot", None) is None or \
            (c.loot.owner != s.player.guid and s.player.guid not in c.loot.allowed):
        return None
    pl = s.player
    if (c.x - pl.x) ** 2 + (c.y - pl.y) ** 2 + (c.z - pl.z) ** 2 > LOOT_DISTANCE ** 2:
        return None
    return c


async def release(s: "WorldSession", guid: int):
    await s.send(Opcode.SMSG_LOOT_RELEASE_RESPONSE, struct.pack("<QB", guid, 1))


async def handle_loot(s: "WorldSession", p: PacketReader):
    guid = p.uint64()
    c = lootable_creature(s, guid)
    if c is None or c.loot.empty():
        await release(s, guid)
        return
    await send_loot_window(s, guid, c.loot)


async def send_loot_window(s: "WorldSession", guid: int, loot: Loot):
    """SMSG_LOOT_RESPONSE : l'argent et les objets que CE joueur peut voir (corps ou coffre)."""
    from .group_loot import slot_type
    s.looting = guid
    await s.server.group_loot.on_open(s, guid, loot)       # premiere ouverture : les jets de des
    me = s.player.guid
    shown = [(i, slot_type(loot, i, me)) for i in loot.items]
    shown = [(i, kind) for i, kind in shown if kind is not None]
    data = struct.pack("<QBIB", guid, CLIENT_LOOT_CORPSE, loot.gold, len(shown))
    mgr = s.server.items
    for i, kind in shown:
        data += struct.pack("<BIIIIIB", i.slot, i.entry, i.count, mgr.templates[i.entry]["displayid"], 0, 0, kind)
    await s.send(Opcode.SMSG_LOOT_RESPONSE, data)


async def handle_loot_money(s: "WorldSession", p: PacketReader):
    c = lootable_creature(s, s.looting)
    if c is None or not c.loot.gold:
        return
    gold, c.loot.gold = c.loot.gold, 0
    # En groupe, l'argent est partage entre les membres proches (« Votre part du butin est de... »)
    sharers = [m for m in s.server.groups.members_near(s, c) if m.player.guid in c.loot.allowed] or [s]
    if len(sharers) > 1:
        part = gold // len(sharers)
        for m in sharers:
            mine = part + (gold - part * len(sharers) if m is s else 0)   # le reste va a celui qui pille
            await m.inventory.modify_money(mine)
            await m.send(Opcode.SMSG_LOOT_MONEY_NOTIFY, struct.pack("<I", mine))
        log.info("%s partage %d pc en %d", s.player.name, gold, len(sharers))
    else:
        await s.inventory.modify_money(gold)
        log.info("%s ramasse %d pc", s.player.name, gold)
    await s.send(Opcode.SMSG_LOOT_CLEAR_MONEY, b"")


async def handle_autostore_loot_item(s: "WorldSession", p: PacketReader):
    from .equipment import EQUIP_ERR_INVENTORY_FULL, send_error
    slot = p.uint8()
    c = lootable_creature(s, s.looting)
    from .group_loot import slot_type
    item = next((i for i in c.loot.items if i.slot == slot and not i.taken), None) if c else None
    if item is None or slot_type(c.loot, item, s.player.guid) != LOOT_SLOT_NORMAL:     # jet en cours, maitre...
        return
    inv = s.inventory
    if not inv.can_store(item.entry, item.count):
        await send_error(s, EQUIP_ERR_INVENTORY_FULL)
        return
    it = await inv.add(item.entry, item.count)
    item.taken = True
    await s.send(Opcode.SMSG_LOOT_REMOVED, struct.pack("<B", slot))
    if it:
        await inv.push_result(it, item.count, from_npc=False)
    log.info("%s ramasse %d x %d", s.player.name, item.count, item.entry)
    await s.quests.on_items_changed(item.entry, item.count)      # « Viande de loup coriace : 3/8 »
    await s.server.gameobjects.refresh_quest_flags(s)            # assez de Recolte de Milly : ne scintille plus


async def handle_loot_release(s: "WorldSession", p: PacketReader):
    guid = p.uint64()
    s.looting = 0
    await release(s, guid)
    obj = lootable_creature(s, guid)
    if obj is not None and obj.loot.looter == s.player.guid:
        obj.loot.released = True                     # chacun son tour : les autres peuvent finir
    from .gameobjects import is_go_guid
    if is_go_guid(guid):
        go = s.server.gameobjects.by_guid.get(guid)
        if go is not None and go.spawned and go.looter == s.player.guid:
            await s.server.gameobjects.on_loot_released(s, go)
        return
    c = s.server.world.creatures.by_guid.get(guid)
    if c is not None and getattr(c, "loot", None) is not None and c.loot.empty() and c.dead:
        await set_lootable(s, c, False)              # plus rien : le corps ne scintille plus
