"""
La banque (etape 27).

DES POSITIONS EN PLUS
  La banque, ce sont juste d'autres cases du joueur, a la suite du sac a dos :
    39-62  les 24 cases de la banque          (PLAYER_FIELD_BANK_SLOT_1..., 2 champs par case)
    63-68  les 6 emplacements de sacs de banque (PLAYER_FIELD_BANKBAG_SLOT_1...)
    6300+  le contenu d'un sac de banque (emplacement x 100 + case, comme les sacs equipes)
  Les champs se suivent : PLAYER_FIELD_INV_SLOT_HEAD + 2 x position marche de 0 a 68. Le client recoit les objets
  de la banque des la connexion ; il ne les montre que quand la fenetre est ouverte.

LES PAQUETS
  CMSG_BANKER_ACTIVATE (pnj) -> SMSG_SHOW_BANK (pnj)     ouvrir la banque (ou le choix « banque » du dialogue)
  Deplacer : les memes paquets que l'inventaire (CMSG_SWAP_ITEM, CMSG_SWAP_INV_ITEM, CMSG_SPLIT_ITEM...),
  avec les positions de la banque. Le serveur refuse si on n'est plus devant le banquier.
  CMSG_AUTOBANK_ITEM (sac, case)          clic droit sur un objet des sacs : il part a la banque
  CMSG_AUTOSTORE_BANK_ITEM (sac, case)    clic droit sur un objet de la banque : il revient dans les sacs
  CMSG_BUY_BANK_SLOT (pnj)                acheter un emplacement de sac de banque (BankBagSlotPrices.dbc :
                                          10 pa, 1 po, 10 po, 25 po, 50 po, 100 po). Le nombre achete est le 3e
                                          octet de PLAYER_BYTES_2 ; SMSG_BUY_BANK_SLOT_RESULT seulement en cas d'echec.

Ce qui est a la banque ne compte pas pour les quetes (comme CMaNGOS) et ne recoit pas le butin.
"""
from __future__ import annotations

import logging
import struct
from typing import TYPE_CHECKING

from ..shared.bytebuf import PacketReader
from . import update_fields as F
from .items import BANK_BAG_SLOT_END, BANK_BAG_SLOT_START, is_bag_slot, position
from .opcodes import Opcode

if TYPE_CHECKING:
    from .session import WorldSession

log = logging.getLogger("world")

UNIT_NPC_FLAG_BANKER = 0x100
ERR_BANKSLOT_FAILED_TOO_MANY, ERR_BANKSLOT_INSUFFICIENT_FUNDS, ERR_BANKSLOT_NOTBANKER = 0, 1, 2
INTERACT_DISTANCE = 10.0


def banker(s: "WorldSession", guid: int):
    from .gossip import visible_creature
    c = visible_creature(s, guid)
    if c is None or not c.values.get(F.UNIT_NPC_FLAGS) & UNIT_NPC_FLAG_BANKER:
        return None
    return c


def at_bank(s: "WorldSession") -> bool:
    """Le banquier ouvert en dernier est-il toujours la, et assez pres ? (WorldSession::CheckBanker)"""
    c = banker(s, getattr(s, "bank_guid", 0)) if getattr(s, "bank_guid", 0) else None
    if c is None:
        return False
    pl = s.player
    return (c.x - pl.x) ** 2 + (c.y - pl.y) ** 2 + (c.z - pl.z) ** 2 <= INTERACT_DISTANCE ** 2


async def show_bank(s: "WorldSession", guid: int):
    if banker(s, guid) is None:
        return
    s.bank_guid = guid
    await s.send(Opcode.SMSG_SHOW_BANK, struct.pack("<Q", guid))
    log.info("%s ouvre sa banque", s.player.name)


async def handle_banker_activate(s: "WorldSession", p: PacketReader):
    await show_bank(s, p.uint64())


async def handle_buy_bank_slot(s: "WorldSession", p: PacketReader):
    guid = p.uint64()
    if banker(s, guid) is None:
        return await s.send(Opcode.SMSG_BUY_BANK_SLOT_RESULT, struct.pack("<I", ERR_BANKSLOT_NOTBANKER))
    v = s.player.values
    slot = v.get_byte(F.PLAYER_BYTES_2, 2) + 1
    prices = s.server.gamedata.bank_slot_prices
    if slot > BANK_BAG_SLOT_END - BANK_BAG_SLOT_START or slot not in prices:
        return await s.send(Opcode.SMSG_BUY_BANK_SLOT_RESULT, struct.pack("<I", ERR_BANKSLOT_FAILED_TOO_MANY))
    price = prices[slot]
    if s.inventory.money < price:
        return await s.send(Opcode.SMSG_BUY_BANK_SLOT_RESULT, struct.pack("<I", ERR_BANKSLOT_INSUFFICIENT_FUNDS))
    v.set_byte(F.PLAYER_BYTES_2, 2, slot)
    await s.server.combat.update_player(s, [F.PLAYER_BYTES_2])
    await s.inventory.modify_money(-price)
    await s.server.chars.execute("UPDATE characters SET bank_slots = ? WHERE guid = ?", (slot, s.player.guid))
    log.info("%s achete l'emplacement de sac de banque %d pour %d pc", s.player.name, slot, price)


async def auto_move(s: "WorldSession", src: int, to_bank: bool):
    """Range l'objet de `src` a la banque (ou dans les sacs) : d'abord sur les piles existantes, puis une case libre."""
    from .equipment import EQUIP_ERR_BANK_FULL, EQUIP_ERR_INVENTORY_FULL, move, send_error
    inv = s.inventory
    it = inv.items.get(src)
    if it is None:
        return
    targets = inv.bank_positions(it.entry) if to_bank else inv.storage_positions(it.entry)
    stack = max(1, inv.template(it.entry)["stackable"])
    if stack > 1:
        for pos in targets:
            other = inv.items.get(pos)
            if other is not None and other is not it and other.entry == it.entry and other.count < stack:
                await move(s, src, pos)
                if inv.items.get(src) is not it:           # tout est passe sur la pile
                    return
    free = next((pos for pos in targets if pos not in inv.items), None)
    if free is None:
        return await send_error(s, EQUIP_ERR_BANK_FULL if to_bank else EQUIP_ERR_INVENTORY_FULL, it)
    await move(s, src, free)


def read_bank_pos(p: PacketReader) -> int:
    bag, slot = p.uint8(), p.uint8()
    if bag != 255 and not is_bag_slot(bag):
        return -1
    return position(bag, slot)


async def handle_autobank_item(s: "WorldSession", p: PacketReader):
    """Clic droit sur un objet des sacs pendant que la banque est ouverte."""
    src = read_bank_pos(p)
    if src >= 0 and at_bank(s) and not s.inventory.is_bank_any(src):
        await auto_move(s, src, to_bank=True)


async def handle_autostore_bank_item(s: "WorldSession", p: PacketReader):
    """Clic droit sur un objet de la banque : il revient dans les sacs (ou l'inverse)."""
    src = read_bank_pos(p)
    if src >= 0 and at_bank(s):
        await auto_move(s, src, to_bank=not s.inventory.is_bank_any(src))
