"""
Le butin de groupe et les jets de des (etape 21).

LES METHODES (choisies par le chef, CMSG_LOOT_METHOD)
  0 chacun pour soi      tout le monde pille tout
  1 chacun son tour      le corps revient a un membre ; quand il referme la fenetre, les autres peuvent finir
  2 maitre du butin      sous le seuil : chacun son tour ; au-dessus : seul le maitre voit l'objet et le donne
  3 butin de groupe      sous le seuil : chacun son tour ; au-dessus : jet de des Besoin / Cupidite / Passer
  4 besoin avant cupidite  pareil, mais « Besoin » est grise pour qui ne peut pas utiliser l'objet
  Le seuil est une qualite (2 = vert, « inhabituel » ; 3 = bleu ; 4 = violet).

CE QUE VOIT CHACUN (Loot::GetSlotTypeForSharedLoot)
  Dans SMSG_LOOT_RESPONSE, chaque objet a un type de case : 0 normal (on peut le prendre), 1 « en vue »
  (un jet est en cours), 2 maitre (le client du maitre affiche la liste des membres). Un objet qu'on ne doit pas
  voir n'est pas envoye du tout.

LES JETS (GroupLootRoll)
  A la premiere ouverture du corps, chaque objet au-dessus du seuil lance un jet pour les membres eligibles :
    SMSG_LOOT_START_ROLL (corps, case, objet, 0, 0, 60 000 ms, choix permis) -> la fenetre de des du client
    CMSG_LOOT_ROLL (corps, case, choix)     0 passer, 1 besoin, 2 cupidite
    SMSG_LOOT_ROLL                          annonce le choix de chacun (« Bob a choisi Besoin pour... »)
    SMSG_LOOT_ROLL_WON                      le gagnant (le plus haut Besoin, sinon la plus haute Cupidite),
                                            l'objet va directement dans ses sacs
    SMSG_LOOT_ALL_PASSED                    tout le monde a passe : l'objet redevient libre
  Le jet se termine quand tout le monde a choisi, ou au bout d'une minute.

MAITRE DU BUTIN
  Le maitre recoit SMSG_LOOT_MASTER_LIST (les membres eligibles) ; son client affiche un menu sur l'objet et
  renvoie CMSG_LOOT_MASTER_GIVE (corps, case, destinataire).
"""
from __future__ import annotations

import logging
import random
import struct
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from ..shared.bytebuf import PacketReader
from .opcodes import Opcode

if TYPE_CHECKING:
    from .session import WorldSession

log = logging.getLogger("world")

FREE_FOR_ALL, ROUND_ROBIN, MASTER_LOOT, GROUP_LOOT, NEED_BEFORE_GREED = 0, 1, 2, 3, 4
SLOT_NORMAL, SLOT_VIEW, SLOT_MASTER = 0, 1, 2
ROLL_PASS, ROLL_NEED, ROLL_GREED = 0, 1, 2
MASK_PASS, MASK_NEED, MASK_GREED = 0x01, 0x02, 0x04
ROLL_TIMEOUT = 60.0
ITEM_CLASS_WEAPON, ITEM_CLASS_ARMOR = 2, 4


@dataclass
class Roll:
    guid: int                                   # le corps
    loot: object
    item: object                                # LootItem
    votes: dict = field(default_factory=dict)   # joueur -> (choix ou None, nombre)
    end: float = 0.0


def slot_type(loot, item, guid: int) -> int | None:
    """Ce que ce joueur voit de cet objet (None = rien)."""
    if item.taken:
        return None
    if item.winner:
        return SLOT_NORMAL if guid == item.winner else None
    method = loot.method
    if method is None or method == FREE_FOR_ALL:
        return SLOT_NORMAL
    turn = SLOT_NORMAL if (loot.released or item.free or guid == loot.looter) else None
    if method == ROUND_ROBIN:
        return turn
    under = item.quality < loot.threshold or item.free
    if under:
        return turn
    if method == MASTER_LOOT:
        return SLOT_MASTER if guid == loot.master else None
    return SLOT_VIEW                                  # un jet de des est (ou sera) en cours


def can_use(s: "WorldSession", t: dict) -> bool:
    """Pour « besoin avant cupidite » : classe, race, maitrise d'arme ou d'armure (Player::CanUseItem)."""
    pl = s.player
    if t["AllowableClass"] not in (-1, 0) and not t["AllowableClass"] & (1 << (pl.cls - 1)):
        return False
    if t["AllowableRace"] not in (-1, 0) and not t["AllowableRace"] & (1 << (pl.race - 1)):
        return False
    weapons, armors = s.proficiency
    if t["class"] == ITEM_CLASS_WEAPON and not weapons & (1 << t["subclass"]):
        return False
    if t["class"] == ITEM_CLASS_ARMOR and t["subclass"] and not armors & (1 << t["subclass"]):
        return False
    return True


class GroupLoot:
    def __init__(self, server):
        self.server = server
        self.rolls: list[Roll] = []

    def session(self, guid: int):
        s = self.server.world.sessions.get(guid)
        return s if s is not None and s.player is not None else None

    def eligible(self, loot) -> list["WorldSession"]:
        return [x for x in (self.session(g) for g in loot.allowed) if x is not None]

    # ------------------------------------------------------------------ preparation (a la mort)
    def setup(self, s: "WorldSession", loot, near: list["WorldSession"]):
        """Le butin d'un groupe : qui le voit, a qui c'est le tour, qui est maitre."""
        g = self.server.groups.group_of(s)
        if g is None:
            return
        loot.method, loot.threshold, loot.master = g.loot_method, g.threshold, g.looter
        if loot.method != FREE_FOR_ALL:
            guids = [m.player.guid for m in near]
            loot.looter = guids[g.next_looter % len(guids)]           # a qui c'est le tour
            g.next_looter += 1
        mgr = self.server.items
        for i in loot.items:
            t = mgr.templates.get(i.entry)
            i.quality = t["Quality"] if t else 0

    # ------------------------------------------------------------------ ouverture
    async def on_open(self, s: "WorldSession", guid: int, loot):
        if loot.method in (GROUP_LOOT, NEED_BEFORE_GREED) and not loot.checked:
            loot.checked = True
            for item in loot.items:
                if not item.taken and slot_type(loot, item, 0) == SLOT_VIEW:
                    await self.start_roll(guid, loot, item)
        if loot.method == MASTER_LOOT and s.player.guid == loot.master:
            members = self.eligible(loot)
            data = struct.pack("<B", len(members)) + b"".join(struct.pack("<Q", m.player.guid) for m in members)
            await s.send(Opcode.SMSG_LOOT_MASTER_LIST, data)

    async def start_roll(self, guid: int, loot, item):
        voters = self.eligible(loot)
        if len(voters) < 2:                               # un seul candidat : pas de jet
            item.free = True
            return
        roll = Roll(guid, loot, item, {m.player.guid: (None, 0) for m in voters}, time.monotonic() + ROLL_TIMEOUT)
        self.rolls.append(roll)
        t = self.server.items.templates[item.entry]
        for m in voters:
            mask = MASK_PASS | MASK_NEED | MASK_GREED
            if loot.method == NEED_BEFORE_GREED and not can_use(m, t):
                mask &= ~MASK_NEED
            await m.send(Opcode.SMSG_LOOT_START_ROLL,
                         struct.pack("<QIIIIIB", guid, item.slot, item.entry, 0, 0, int(ROLL_TIMEOUT * 1000), mask))
        log.info("Jet de des pour %s (%d joueurs)", t["name"], len(voters))

    # ------------------------------------------------------------------ voter
    async def send_roll(self, roll: Roll, who: int, number: int, kind: int):
        data = struct.pack("<QIQIIIBBB", roll.guid, roll.item.slot, who, roll.item.entry, 0, 0, number, kind, 0)
        for g in roll.votes:
            m = self.session(g)
            if m is not None:
                await m.send(Opcode.SMSG_LOOT_ROLL, data)

    async def handle_roll(self, s: "WorldSession", p: PacketReader):
        guid, slot, kind = p.uint64(), p.uint32(), p.uint8()
        me = s.player.guid
        roll = next((r for r in self.rolls if r.guid == guid and r.item.slot == slot), None)
        if roll is None or roll.votes.get(me, (1, 0))[0] is not None or kind > ROLL_GREED:
            return
        if kind == ROLL_NEED and roll.loot.method == NEED_BEFORE_GREED and \
                not can_use(s, self.server.items.templates[roll.item.entry]):
            return
        number = random.randint(1, 100) if kind != ROLL_PASS else 0
        roll.votes[me] = (kind, number)
        # Comme GroupLootRoll::PlayerVote : on annonce le choix, pas encore le nombre
        await self.send_roll(roll, me, *{ROLL_PASS: (128, 128), ROLL_NEED: (0, 0), ROLL_GREED: (128, 2)}[kind])
        log.info("%s : %s (%d)", s.player.name, {0: "passe", 1: "besoin", 2: "cupidite"}[kind], number)
        if all(v[0] is not None for v in roll.votes.values()):
            await self.finish(roll)

    async def tick(self, now: float):
        for roll in [r for r in self.rolls if now >= r.end]:
            await self.finish(roll)

    async def finish(self, roll: Roll):
        if roll not in self.rolls:
            return
        self.rolls.remove(roll)
        item = roll.item
        votes = [(g, v) for g, v in roll.votes.items() if v[0] in (ROLL_NEED, ROLL_GREED)]
        needs = [(g, v) for g, v in votes if v[0] == ROLL_NEED]
        pool = needs or votes
        t = self.server.items.templates[item.entry]
        if not pool:
            item.free = True                                # tout le monde a passe : l'objet est libre
            data = struct.pack("<QIIII", roll.guid, item.slot, item.entry, 0, 0)
            for g in roll.votes:
                m = self.session(g)
                if m is not None:
                    await m.send(Opcode.SMSG_LOOT_ALL_PASSED, data)
            log.info("Tout le monde passe sur %s", t["name"])
            return
        winner, (kind, number) = max(pool, key=lambda gv: gv[1][1])
        # Les nombres de tout le monde (les cupidites sont tues si quelqu'un a fait Besoin)
        for g, (k, n) in roll.votes.items():
            if k is None:
                await self.send_roll(roll, g, 128, 128)
            elif k == ROLL_PASS or (k == ROLL_GREED and kind == ROLL_NEED):
                continue
            else:
                await self.send_roll(roll, g, n, k)
        data = struct.pack("<QIIIIQBB", roll.guid, item.slot, item.entry, 0, 0, winner, number, kind)
        for g in roll.votes:
            m = self.session(g)
            if m is not None:
                await m.send(Opcode.SMSG_LOOT_ROLL_WON, data)
        w = self.session(winner)
        log.info("%s gagne %s (%s %d)", w.player.name if w else winner, t["name"], "besoin" if kind == 1 else "cupidite", number)
        if w is None or not await give_item(w, roll.guid, item):
            item.winner = winner                            # sacs pleins : l'objet l'attend dans le corps

    # ------------------------------------------------------------------ maitre du butin
    async def handle_master_give(self, s: "WorldSession", p: PacketReader):
        from .equipment import EQUIP_ERR_ITEM_NOT_FOUND, send_error
        from .loot import lootable_creature
        guid, slot, target = p.uint64(), p.uint8(), p.uint64()
        obj = lootable_creature(s, guid)
        if obj is None or obj.loot.method != MASTER_LOOT or obj.loot.master != s.player.guid:
            return
        item = next((i for i in obj.loot.items if i.slot == slot), None)
        dest = self.session(target)
        if item is None or slot_type(obj.loot, item, s.player.guid) != SLOT_MASTER:
            await send_error(s, EQUIP_ERR_ITEM_NOT_FOUND)
            return
        if dest is None or target not in obj.loot.allowed:
            return
        if await give_item(dest, guid, item):
            log.info("%s (maitre du butin) donne %d a %s", s.player.name, item.entry, dest.player.name)


async def give_item(s: "WorldSession", loot_guid: int, item) -> bool:
    """L'objet va dans les sacs de `s` ; ceux qui regardent le corps le voient disparaitre."""
    from .equipment import EQUIP_ERR_INVENTORY_FULL, send_error
    inv = s.inventory
    if not inv.can_store(item.entry, item.count):
        await send_error(s, EQUIP_ERR_INVENTORY_FULL)
        return False
    it = await inv.add(item.entry, item.count)
    item.taken = True
    for m in s.server.world.online():
        if m.looting == loot_guid:
            await m.send(Opcode.SMSG_LOOT_REMOVED, struct.pack("<B", item.slot))
    if it:
        await inv.push_result(it, item.count, from_npc=False)
    await s.quests.on_items_changed(item.entry, item.count)
    return True
