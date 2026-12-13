"""
L'inventaire "vivant" d'un joueur connecte : ajouter, empiler, retirer des objets, et l'argent.

Chaque changement est envoye au client avec les trois outils de SMSG_UPDATE_OBJECT :
  - un objet nouveau          -> bloc de CREATION (TYPEID_ITEM, ou TYPEID_CONTAINER pour un sac)
  - une pile qui grossit      -> bloc de VALEURS sur l'objet (ITEM_FIELD_STACK_COUNT)
  - un objet qui disparait    -> SMSG_DESTROY_OBJECT
et un bloc de VALEURS sur le « contenant » dont une case change :
  - le JOUEUR pour l'equipement et le sac a dos (PLAYER_FIELD_INV_SLOT_*)
  - le SAC pour ce qu'il contient (CONTAINER_FIELD_SLOT_*), depuis l'etape 14
Chaque objet sait aussi ou il est range : ITEM_FIELD_CONTAINED = le joueur, ou le sac.

Les objets sont reperes par une POSITION (voir items.position) : 0-38 sur le joueur, 1900+ dans un sac.
"""
from __future__ import annotations

import logging
import struct
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from . import update_fields as F
from .items import (BACKPACK_END, BACKPACK_START, BAG_SLOT_END, BAG_SLOT_START, BANK_BAG_SLOT_END,
                    BANK_BAG_SLOT_START, BANK_SLOT_END, BANK_SLOT_START, EQUIPMENT_END, INVTYPE_BAG,
                    bag_and_slot, item_guid)
from .opcodes import Opcode
from .update import UPDATEFLAG_ALL, UpdateValues, create_block, update_packets, values_update_packet

if TYPE_CHECKING:
    from .session import WorldSession

log = logging.getLogger("world")

MAX_MONEY = 0x7FFFFFFF            # ~214 748 pieces d'or : limite du client 1.12


@dataclass
class InvItem:
    low: int                       # numero de l'objet (table items)
    slot: int                      # POSITION (0-38 sur le joueur, 1900+ dans un sac)
    entry: int
    count: int
    values: UpdateValues = field(repr=False, default=None)

    @property
    def guid(self) -> int:
        return item_guid(self.low)


class Inventory:
    def __init__(self, session: "WorldSession"):
        self.s = session
        self.items: dict[int, InvItem] = {}            # position -> objet

    @property
    def player(self):
        return self.s.player

    def template(self, entry: int) -> dict:
        return self.s.server.items.templates[entry]

    def by_guid(self, guid: int) -> InvItem | None:
        return next((it for it in self.items.values() if it.guid == guid), None)

    # ------------------------------------------------------------------ les sacs
    def is_bag(self, it: InvItem) -> bool:
        return self.template(it.entry)["InventoryType"] == INVTYPE_BAG

    def bag(self, bag_slot: int) -> InvItem | None:
        """Le sac equipe dans l'emplacement 19-22, s'il y en a un."""
        it = self.items.get(bag_slot)
        return it if it is not None and self.is_bag(it) else None

    def bag_size(self, bag_slot: int) -> int:
        b = self.bag(bag_slot)
        return self.template(b.entry)["ContainerSlots"] if b else 0

    def bag_contents(self, bag_slot: int) -> list[InvItem]:
        return [it for pos, it in self.items.items() if pos // 100 == bag_slot]

    def fits_bag(self, entry: int, bag_slot: int) -> bool:
        """ItemCanGoIntoBag : un sac ordinaire prend tout ; un sac special (carquois, sac d'ames, d'herbes...)
        seulement les objets de sa famille (colonne BagFamily de l'objet)."""
        bag = self.template(self.bag(bag_slot).entry)
        family = self.template(entry)["BagFamily"]
        if bag["class"] == 1:                                     # sac
            needed = {0: None, 1: 3, 2: 6, 3: 7, 4: 8}.get(bag["subclass"], -1)   # ames, herbes, enchant., ingen.
        elif bag["class"] == 11:                                  # carquois (fleches) / giberne (balles)
            needed = {2: 1, 3: 2}.get(bag["subclass"], -1)
        else:
            return False
        return needed is None or family == needed

    def storage_positions(self, entry: int | None = None) -> list[int]:
        """Toutes les cases de rangement, dans l'ordre : le sac a dos, puis chaque sac equipe."""
        out = list(range(BACKPACK_START, BACKPACK_END))
        for bag_slot in range(BAG_SLOT_START, BAG_SLOT_END):
            if self.bag(bag_slot) and (entry is None or self.fits_bag(entry, bag_slot)):
                out += [bag_slot * 100 + i for i in range(self.bag_size(bag_slot))]
        return out

    def bank_positions(self, entry: int | None = None) -> list[int]:
        """Les cases de la banque : les 24 cases, puis chaque sac de banque (etape 27)."""
        out = list(range(BANK_SLOT_START, BANK_SLOT_END))
        for bag_slot in range(BANK_BAG_SLOT_START, BANK_BAG_SLOT_END):
            if self.bag(bag_slot) and (entry is None or self.fits_bag(entry, bag_slot)):
                out += [bag_slot * 100 + i for i in range(self.bag_size(bag_slot))]
        return out

    def is_bank(self, pos: int) -> bool:
        """Une case de rangement de la banque (pas les emplacements de sacs 63-68 eux-memes)."""
        if BANK_SLOT_START <= pos < BANK_SLOT_END:
            return True
        bag_slot, idx = bag_and_slot(pos)
        return pos >= 100 and BANK_BAG_SLOT_START <= bag_slot < BANK_BAG_SLOT_END \
            and self.bag(bag_slot) is not None and idx < self.bag_size(bag_slot)

    def is_bank_any(self, pos: int) -> bool:
        """Tout ce qui est a la banque : cases, emplacements de sacs de banque, contenu de ces sacs."""
        return self.is_bank(pos) or BANK_BAG_SLOT_START <= pos < BANK_BAG_SLOT_END

    def is_container_pos(self, pos: int) -> bool:
        """Une case ou l'on range (sacs ou banque) : la ou les piles peuvent se completer."""
        return self.is_storage(pos) or self.is_bank(pos)

    def is_storage(self, pos: int) -> bool:
        if BACKPACK_START <= pos < BACKPACK_END:
            return True
        bag_slot, idx = bag_and_slot(pos)
        return pos >= 100 and BAG_SLOT_START <= bag_slot < BAG_SLOT_END and self.bag(bag_slot) is not None \
            and idx < self.bag_size(bag_slot)

    # ------------------------------------------------------------------ relier un objet a une case
    def link(self, pos: int, it: InvItem | None, changes: dict):
        """Met (ou retire) l'objet dans la case `pos` : champ du joueur ou du sac, et ITEM_FIELD_CONTAINED.
        `changes` accumule {guid: (valeurs, [champs])} a envoyer ensuite avec send_changes."""
        pl = self.player
        if pos < 100:
            owner, field_ = pl, F.PLAYER_FIELD_INV_SLOT_HEAD + 2 * pos
            container_guid = pl.guid
            if pos < EQUIPMENT_END:                     # la tenue visible par les autres
                vf = F.PLAYER_VISIBLE_ITEM_1_0 + F.VISIBLE_ITEM_STRIDE * pos
                pl.values.set_uint32(vf, it.entry if it else 0)
                changes.setdefault(pl.guid, (pl.values, []))[1].append(vf)
        else:
            owner = self.bag(pos // 100)
            field_ = F.CONTAINER_FIELD_SLOT_1 + 2 * (pos % 100)
            container_guid = owner.guid
        owner.values.set_uint64(field_, it.guid if it else 0)
        changes.setdefault(owner.guid, (owner.values, []))[1].extend([field_, field_ + 1])
        if it is not None and it.values.get(F.ITEM_FIELD_CONTAINED) | (it.values.get(F.ITEM_FIELD_CONTAINED + 1) << 32) \
                != container_guid:
            it.values.set_uint64(F.ITEM_FIELD_CONTAINED, container_guid)
            changes.setdefault(it.guid, (it.values, []))[1].extend([F.ITEM_FIELD_CONTAINED, F.ITEM_FIELD_CONTAINED + 1])

    async def send_changes(self, changes: dict):
        pl = self.player
        for guid, (values, fields) in changes.items():
            await self.s.send(Opcode.SMSG_UPDATE_OBJECT, values_update_packet(guid, values, sorted(set(fields))))
        visible = [f for f in changes.get(pl.guid, (None, []))[1]
                   if F.PLAYER_VISIBLE_ITEM_1_0 <= f < F.PLAYER_VISIBLE_ITEM_1_0 + F.VISIBLE_ITEM_STRIDE * 19]
        if visible:                                      # les autres joueurs voient la nouvelle tenue
            await self.s.server.world.send_to_viewers(self.s, Opcode.SMSG_UPDATE_OBJECT,
                                                      values_update_packet(pl.guid, pl.values, sorted(set(visible))))

    def create_packets(self, its: list[InvItem]) -> list[bytes]:
        mgr = self.s.server.items
        return update_packets([create_block(it.guid, mgr.type_id(it.entry), UPDATEFLAG_ALL, (0, 0, 0, 0),
                                            self.s.server.uptime_ms(), it.values) for it in its])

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
    def free_slots(self, entry: int | None = None) -> list[int]:
        return [p for p in self.storage_positions(entry) if p not in self.items]

    def can_store(self, entry: int, count: int) -> bool:
        stack = max(1, self.template(entry)["stackable"])
        room = sum(stack - it.count for it in self.items.values()
                   if it.entry == entry and it.slot >= BACKPACK_START and self.is_storage(it.slot))
        return room + stack * len(self.free_slots(entry)) >= count

    async def add(self, entry: int, count: int) -> InvItem | None:
        """Range `count` exemplaires : d'abord dans les piles existantes, puis dans de nouvelles cases
        (sac a dos, puis les sacs). Renvoie le dernier objet touche (pour SMSG_ITEM_PUSH_RESULT)."""
        mgr, chars, pl = self.s.server.items, self.s.server.chars, self.player
        await mgr.load_templates([entry])
        stack = max(1, mgr.templates[entry]["stackable"])
        created, changes, touched = [], {}, None
        order = {p: i for i, p in enumerate(self.storage_positions())}

        for it in sorted(self.items.values(), key=lambda i: order.get(i.slot, 9999)):   # 1. completer les piles
            if count <= 0:
                break
            if it.entry == entry and it.slot in order and it.count < stack:
                n = min(stack - it.count, count)
                it.count += n
                count -= n
                it.values.set_uint32(F.ITEM_FIELD_STACK_COUNT, it.count)
                await chars.set_item_count(it.low, it.count)
                await self.s.send(Opcode.SMSG_UPDATE_OBJECT,
                                  values_update_packet(it.guid, it.values, [F.ITEM_FIELD_STACK_COUNT]))
                touched = it

        while count > 0:                                                  # 2. nouvelles cases
            free = self.free_slots(entry)
            if not free:
                break
            n = min(stack, count)
            count -= n
            pos = free[0]
            low = await chars.insert_item(pl.guid, pos, entry, n)
            it = InvItem(low, pos, entry, n, mgr.build_values(low, entry, n, pl.guid))
            self.items[pos] = it
            self.link(pos, it, changes)
            created.append(it)
            touched = it

        for packet in self.create_packets(created):
            await self.s.send(Opcode.SMSG_UPDATE_OBJECT, packet)
        for it in created:                    # deja cree avec le bon contenant : pas besoin de le renvoyer
            changes.pop(it.guid, None)
        await self.send_changes(changes)
        return touched

    # ------------------------------------------------------------------ retirer
    async def remove(self, it: InvItem, count: int | None = None):
        """Retire `count` exemplaires (toute la pile si None ou >= quantite)."""
        chars = self.s.server.chars
        if count is not None and count < it.count:
            it.count -= count
            it.values.set_uint32(F.ITEM_FIELD_STACK_COUNT, it.count)
            await chars.set_item_count(it.low, it.count)
            await self.s.send(Opcode.SMSG_UPDATE_OBJECT,
                              values_update_packet(it.guid, it.values, [F.ITEM_FIELD_STACK_COUNT]))
            return
        changes = {}
        self.link(it.slot, None, changes)
        del self.items[it.slot]
        await chars.delete_item(it.low)
        await self.send_changes(changes)
        await self.s.send(Opcode.SMSG_DESTROY_OBJECT, struct.pack("<Q", it.guid))

    # ------------------------------------------------------------------ message "Vous recevez..."
    async def push_result(self, it: InvItem, count: int, from_npc: bool = True):
        bag, slot = bag_and_slot(it.slot)
        w = struct.pack("<QIII", self.player.guid, 1 if from_npc else 0, 0, 1)
        w += struct.pack("<B", bag)                                   # 255 = le sac principal, ou 19-22
        w += struct.pack("<iIIiI", slot if it.count == count else -1, it.entry, 0, 0, count)
        await self.s.send(Opcode.SMSG_ITEM_PUSH_RESULT, w)
