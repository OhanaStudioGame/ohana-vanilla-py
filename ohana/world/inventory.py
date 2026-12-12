"""
L'inventaire "vivant" d'un joueur connecte : ajouter, empiler, retirer des objets, et l'argent.

Chaque changement est envoye au client avec les trois outils de SMSG_UPDATE_OBJECT :
  - un objet nouveau          -> bloc de CREATION (TYPEID_ITEM)
  - une pile qui grossit      -> bloc de VALEURS sur l'objet (ITEM_FIELD_STACK_COUNT)
  - un objet qui disparait    -> SMSG_DESTROY_OBJECT
et, sur le joueur, un bloc de VALEURS pour les champs modifies (l'emplacement qui change
de contenu, l'argent). Tout est aussi enregistre dans la base des personnages.
"""
from __future__ import annotations

import logging
import struct
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from . import update_fields as F
from .items import BACKPACK_END, BACKPACK_START, EQUIPMENT_END, item_guid
from .opcodes import Opcode
from .update import UPDATEFLAG_ALL, UpdateValues, create_block, update_packets, values_update_packet
from .update_fields import TYPEID_ITEM

if TYPE_CHECKING:
    from .session import WorldSession

log = logging.getLogger("world")

MAX_MONEY = 0x7FFFFFFF            # ~214 748 pieces d'or : limite du client 1.12


@dataclass
class InvItem:
    low: int                       # numero de l'objet (table items)
    slot: int
    entry: int
    count: int
    values: UpdateValues = field(repr=False, default=None)

    @property
    def guid(self) -> int:
        return item_guid(self.low)


class Inventory:
    def __init__(self, session: "WorldSession"):
        self.s = session
        self.items: dict[int, InvItem] = {}            # emplacement -> objet

    @property
    def player(self):
        return self.s.player

    def by_guid(self, guid: int) -> InvItem | None:
        return next((it for it in self.items.values() if it.guid == guid), None)

    # ------------------------------------------------------------------ argent
    @property
    def money(self) -> int:
        return self.player.values.get(F.PLAYER_FIELD_COINAGE)

    async def modify_money(self, delta: int):
        new = max(0, min(MAX_MONEY, self.money + delta))
        self.player.values.set_uint32(F.PLAYER_FIELD_COINAGE, new)
        await self.s.server.chars.set_money(self.player.guid, new)
        await self.s.send(Opcode.SMSG_UPDATE_OBJECT,
                          values_update_packet(self.player.guid, self.player.values, [F.PLAYER_FIELD_COINAGE]))

    # ------------------------------------------------------------------ ajouter
    def free_slots(self) -> list[int]:
        return [s for s in range(BACKPACK_START, BACKPACK_END) if s not in self.items]

    def can_store(self, entry: int, count: int) -> bool:
        t = self.s.server.items.templates[entry]
        stack = max(1, t["stackable"])
        room = sum(stack - it.count for it in self.items.values() if it.entry == entry and it.slot >= BACKPACK_START)
        return room + stack * len(self.free_slots()) >= count

    async def add(self, entry: int, count: int) -> InvItem | None:
        """Range `count` exemplaires : d'abord dans les piles existantes, puis dans de nouvelles cases.
        Renvoie le dernier objet touche (pour SMSG_ITEM_PUSH_RESULT)."""
        mgr, chars, pl = self.s.server.items, self.s.server.chars, self.player
        await mgr.load_templates([entry])
        stack = max(1, mgr.templates[entry]["stackable"])
        blocks, player_fields, touched = [], [], None

        for it in sorted(self.items.values(), key=lambda i: i.slot):     # 1. completer les piles
            if count <= 0:
                break
            if it.entry == entry and it.slot >= BACKPACK_START and it.count < stack:
                n = min(stack - it.count, count)
                it.count += n
                count -= n
                it.values.set_uint32(F.ITEM_FIELD_STACK_COUNT, it.count)
                await chars.set_item_count(it.low, it.count)
                await self.s.send(Opcode.SMSG_UPDATE_OBJECT,
                                  values_update_packet(it.guid, it.values, [F.ITEM_FIELD_STACK_COUNT]))
                touched = it

        while count > 0:                                                  # 2. nouvelles cases
            free = self.free_slots()
            if not free:
                break
            n = min(stack, count)
            count -= n
            slot = free[0]
            low = await chars.insert_item(pl.guid, slot, entry, n)
            it = InvItem(low, slot, entry, n, mgr.build_values(low, entry, n, pl.guid))
            self.items[slot] = it
            pl.values.set_uint64(F.PLAYER_FIELD_INV_SLOT_HEAD + 2 * slot, it.guid)
            player_fields += [F.PLAYER_FIELD_INV_SLOT_HEAD + 2 * slot, F.PLAYER_FIELD_INV_SLOT_HEAD + 2 * slot + 1]
            blocks.append(create_block(it.guid, TYPEID_ITEM, UPDATEFLAG_ALL, (0, 0, 0, 0),
                                       self.s.server.uptime_ms(), it.values))
            touched = it

        if blocks:
            for packet in update_packets(blocks):
                await self.s.send(Opcode.SMSG_UPDATE_OBJECT, packet)
            await self.s.send(Opcode.SMSG_UPDATE_OBJECT, values_update_packet(pl.guid, pl.values, player_fields))
        return touched

    # ------------------------------------------------------------------ retirer
    async def remove(self, it: InvItem, count: int | None = None):
        """Retire `count` exemplaires (toute la pile si None ou >= quantite)."""
        chars, pl = self.s.server.chars, self.player
        if count is not None and count < it.count:
            it.count -= count
            it.values.set_uint32(F.ITEM_FIELD_STACK_COUNT, it.count)
            await chars.set_item_count(it.low, it.count)
            await self.s.send(Opcode.SMSG_UPDATE_OBJECT,
                              values_update_packet(it.guid, it.values, [F.ITEM_FIELD_STACK_COUNT]))
            return
        del self.items[it.slot]
        await chars.delete_item(it.low)
        base = F.PLAYER_FIELD_INV_SLOT_HEAD + 2 * it.slot
        pl.values.set_uint64(base, 0)
        fields = [base, base + 1]
        if it.slot < EQUIPMENT_END:                     # un objet equipe disparait de la tenue visible
            pl.values.set_uint32(F.PLAYER_VISIBLE_ITEM_1_0 + F.VISIBLE_ITEM_STRIDE * it.slot, 0)
            fields.append(F.PLAYER_VISIBLE_ITEM_1_0 + F.VISIBLE_ITEM_STRIDE * it.slot)
        await self.s.send(Opcode.SMSG_UPDATE_OBJECT, values_update_packet(pl.guid, pl.values, fields))
        await self.s.send(Opcode.SMSG_DESTROY_OBJECT, struct.pack("<Q", it.guid))

    # ------------------------------------------------------------------ message "Vous recevez..."
    async def push_result(self, it: InvItem, count: int, from_npc: bool = True):
        w = struct.pack("<QIII", self.player.guid, 1 if from_npc else 0, 0, 1)
        w += struct.pack("<B", 255)                                   # 255 = le sac principal
        w += struct.pack("<iIIiI", it.slot if it.count == count else -1, it.entry, 0, 0, count)
        await self.s.send(Opcode.SMSG_ITEM_PUSH_RESULT, w)
