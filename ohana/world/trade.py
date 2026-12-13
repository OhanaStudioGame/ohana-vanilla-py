"""
Les echanges entre joueurs (etape 22).

LE DEROULEMENT (TradeHandler.cpp de CMaNGOS)
  A clique « Echanger » sur B  -> CMSG_INITIATE_TRADE (guid de B)
                               <- B recoit SMSG_TRADE_STATUS (1 BEGIN_TRADE, guid de A) : « A veut echanger »
  B accepte                    -> CMSG_BEGIN_TRADE
                               <- les deux recoivent SMSG_TRADE_STATUS (2 OPEN_WINDOW) : la fenetre s'ouvre
  chacun pose ses objets       -> CMSG_SET_TRADE_ITEM (case 0-6, sac, case du sac) / CMSG_CLEAR_TRADE_ITEM (case)
  et son argent                -> CMSG_SET_TRADE_GOLD (pieces de cuivre)
                               <- SMSG_TRADE_STATUS_EXTENDED a chacun : son offre (0) et celle de l'autre (1)
  chacun clique « Echanger »   -> CMSG_ACCEPT_TRADE (version de l'offre de l'autre qu'il accepte)
                               <- l'autre voit le bouton vert : SMSG_TRADE_STATUS (4 TRADE_ACCEPT)
  les deux ont accepte         -> les objets et l'argent changent de mains, SMSG_TRADE_STATUS (8 TRADE_COMPLETE)
  Toute modification d'une offre annule les deux acceptations (7 BACK_TO_TRADE) : on ne peut pas glisser un
  objet de moins au dernier moment. Les numeros de version (« state index ») servent a la meme chose : si
  l'offre a change apres ce que le client a vu, son acceptation est ignoree.

LES CASES
  7 cases : 0-5 sont echangees, la 6 « ne sera pas echangee » (elle sert aux sorts poses sur un objet de l'autre,
  comme un enchantement : pas encore gere).

CE QU'ON NE PEUT PAS ECHANGER (Item::CanBeTraded)
  un objet lie (« Lie quand ramasse », objet de quete, ou « Lie quand equipe » deja porte), un objet equipe,
  un sac equipe ou un sac qui n'est pas vide.

Annulation : CMSG_CANCEL_TRADE, mort, deconnexion, ou plus de 11 metres entre les deux (3 TRADE_CANCELED,
10 TARGET_TO_FAR).
"""
from __future__ import annotations

import logging
import struct
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from ..shared.bytebuf import PacketReader
from . import update_fields as F
from .items import BACKPACK_START, BAG_SLOT_END, BAG_SLOT_START, EQUIPMENT_END, ITEM_FLAG_BOUND, position
from .opcodes import Opcode

if TYPE_CHECKING:
    from .session import WorldSession

log = logging.getLogger("world")

TRADE_STATUS_BUSY, TRADE_STATUS_BEGIN_TRADE, TRADE_STATUS_OPEN_WINDOW, TRADE_STATUS_TRADE_CANCELED = 0, 1, 2, 3
TRADE_STATUS_TRADE_ACCEPT, TRADE_STATUS_NO_TARGET, TRADE_STATUS_BACK_TO_TRADE = 4, 6, 7
TRADE_STATUS_TRADE_COMPLETE, TRADE_STATUS_TARGET_TO_FAR, TRADE_STATUS_CLOSE_WINDOW = 8, 10, 12
TRADE_STATUS_WRONG_FACTION, TRADE_STATUS_IGNORE_YOU, TRADE_STATUS_YOU_DEAD, TRADE_STATUS_TARGET_DEAD = 11, 14, 17, 18
TRADE_STATUS_TARGET_LOGOUT = 20
TRADE_SLOT_COUNT, TRADE_SLOT_TRADED = 7, 6
TRADE_DISTANCE = 11.0
BIND_WHEN_PICKED_UP, BIND_QUEST_ITEM = 1, 4
EQUIP_ERR_NOT_ENOUGH_MONEY, EQUIP_ERR_INVENTORY_FULL = 39, 50


@dataclass
class TradeData:
    """L'offre d'un des deux joueurs (TradeData de CMaNGOS)."""
    me: "WorldSession"
    trader: "WorldSession"
    items: list = field(default_factory=lambda: [0] * TRADE_SLOT_COUNT)      # guids d'objets
    money: int = 0
    accepted: bool = False
    window_open: bool = False
    client_state: int = 1                   # demandes du client (il ignore une mise a jour plus ancienne)
    server_state: int = 1                   # version de l'offre, augmentee a chaque changement

    def other(self) -> "TradeData":
        return self.trader.trade


def distance(a: "WorldSession", b: "WorldSession") -> float:
    pa, pb = a.player, b.player
    if (pa.map, pa.instance) != (pb.map, pb.instance):
        return 1e9
    return ((pa.x - pb.x) ** 2 + (pa.y - pb.y) ** 2 + (pa.z - pb.z) ** 2) ** 0.5


async def send_status(s: "WorldSession", status: int, guid: int = 0, result: int = 0):
    data = struct.pack("<I", status)
    if status == TRADE_STATUS_BEGIN_TRADE:
        data += struct.pack("<Q", guid)
    elif status == TRADE_STATUS_CLOSE_WINDOW:
        data += struct.pack("<IBI", result, 0, 0)
    await s.send(Opcode.SMSG_TRADE_STATUS, data)


def can_be_traded(s: "WorldSession", it) -> bool:
    t = s.server.items.templates[it.entry]
    if t["bonding"] in (BIND_WHEN_PICKED_UP, BIND_QUEST_ITEM) or it.values.get(F.ITEM_FIELD_FLAGS) & ITEM_FLAG_BOUND:
        return False
    if it.slot < EQUIPMENT_END or BAG_SLOT_START <= it.slot < BAG_SLOT_END:
        return False                                        # equipe, ou sac en place
    return True


async def send_update(s: "WorldSession", view: TradeData, trader_state: bool):
    """SMSG_TRADE_STATUS_EXTENDED : l'offre de `view` vue par `s`."""
    data = struct.pack("<BIIII", 1 if trader_state else 0, view.client_state, view.server_state, view.money, 0)
    owner = view.me
    for i in range(TRADE_SLOT_COUNT):
        data += struct.pack("<B", i)
        it = owner.inventory.by_guid(view.items[i]) if view.items[i] else None
        if it is None:
            data += bytes(15 * 4)
            continue
        t = owner.server.items.templates[it.entry]
        v = it.values
        data += struct.pack("<IIIIQIQIIIIII", it.entry, t["displayid"], it.count, 0, 0, 0, 0,
                            v.get(F.ITEM_FIELD_SPELL_CHARGES), 0, 0, t.get("lockid") or 0,
                            v.get(F.ITEM_FIELD_MAXDURABILITY), v.get(F.ITEM_FIELD_DURABILITY))
    await s.send(Opcode.SMSG_TRADE_STATUS_EXTENDED, data)


async def changed(td: TradeData):
    """Une offre a change : les deux acceptations tombent, et les deux fenetres sont mises a jour."""
    await set_accepted(td, False)
    await set_accepted(td.other(), False)
    td.server_state += 1
    await send_update(td.trader, td, True)                 # l'offre, chez l'autre
    await send_update(td.me, td, False)                    # et chez soi


async def set_accepted(td: TradeData, state: bool, crosssend: bool = False):
    td.accepted = state
    if not state:
        await send_status(td.trader if crosssend else td.me, TRADE_STATUS_BACK_TO_TRADE)


async def cancel(s: "WorldSession", status: int = TRADE_STATUS_TRADE_CANCELED, sendback: bool = True):
    """Player::TradeCancel : « Echange annule » des deux cotes."""
    td = s.trade
    if td is None:
        return
    other = td.trader
    if sendback:
        await send_status(s, status)
    if other.player is not None:
        await send_status(other, status)
    s.trade = None
    other.trade = None
    log.info("Echange entre %s et %s annule", s.player.name if s.player else "?",
             other.player.name if other.player else "?")


# ---------------------------------------------------------------------- les paquets
async def handle_initiate(s: "WorldSession", p: PacketReader):
    guid = p.uint64()
    if s.trade is not None:
        return
    if s.dead:
        return await send_status(s, TRADE_STATUS_YOU_DEAD)
    other = s.server.world.sessions.get(guid)
    if other is None or other.player is None:
        return await send_status(s, TRADE_STATUS_NO_TARGET)
    if other is s or other.trade is not None:
        return await send_status(s, TRADE_STATUS_BUSY)
    if other.dead:
        return await send_status(s, TRADE_STATUS_TARGET_DEAD)
    from .groups import team
    if team(other.player.race) != team(s.player.race):
        return await send_status(s, TRADE_STATUS_WRONG_FACTION)
    if distance(s, other) > TRADE_DISTANCE:
        return await send_status(s, TRADE_STATUS_TARGET_TO_FAR)
    s.trade, other.trade = TradeData(s, other), TradeData(other, s)
    await send_status(other, TRADE_STATUS_BEGIN_TRADE, s.player.guid)
    log.info("%s propose un echange a %s", s.player.name, other.player.name)


async def handle_begin(s: "WorldSession", p: PacketReader):
    td = s.trade
    if td is None or td.window_open:
        return
    td.window_open = td.other().window_open = True
    await send_status(td.trader, TRADE_STATUS_OPEN_WINDOW)
    await send_status(s, TRADE_STATUS_OPEN_WINDOW)


async def handle_busy(s: "WorldSession", p: PacketReader):
    await cancel(s, TRADE_STATUS_BUSY)


async def handle_ignore(s: "WorldSession", p: PacketReader):
    await cancel(s, TRADE_STATUS_IGNORE_YOU)


async def handle_cancel(s: "WorldSession", p: PacketReader):
    await cancel(s)


async def handle_set_gold(s: "WorldSession", p: PacketReader):
    gold = p.uint32()
    td = s.trade
    if td is None:
        return
    td.client_state += 1
    if gold == td.money:
        return await send_update(s, td, False)
    if gold > s.inventory.money:
        return await send_status(s, TRADE_STATUS_CLOSE_WINDOW, result=EQUIP_ERR_NOT_ENOUGH_MONEY)
    td.money = gold
    await changed(td)


async def handle_set_item(s: "WorldSession", p: PacketReader):
    trade_slot, bag, slot = p.uint8(), p.uint8(), p.uint8()
    td = s.trade
    if td is None:
        return
    td.client_state += 1
    if trade_slot >= TRADE_SLOT_COUNT:
        return await send_status(s, TRADE_STATUS_TRADE_CANCELED)
    it = s.inventory.items.get(position(bag, slot)) if bag == 255 or BAG_SLOT_START <= bag < BAG_SLOT_END else None
    if it is None or (trade_slot != TRADE_SLOT_TRADED and not can_be_traded(s, it)) or it.guid in td.items:
        return await send_status(s, TRADE_STATUS_TRADE_CANCELED)
    if td.items[trade_slot] == it.guid:
        return await send_update(s, td, False)
    td.items[trade_slot] = it.guid
    await changed(td)


async def handle_clear_item(s: "WorldSession", p: PacketReader):
    trade_slot = p.uint8()
    td = s.trade
    if td is None:
        return
    td.client_state += 1
    if trade_slot >= TRADE_SLOT_COUNT or not td.items[trade_slot]:
        return
    td.items[trade_slot] = 0
    await changed(td)


async def handle_unaccept(s: "WorldSession", p: PacketReader):
    if s.trade is not None:
        await set_accepted(s.trade, False, crosssend=True)


def traded_items(td: TradeData) -> list:
    return [it for it in (td.me.inventory.by_guid(g) for g in td.items[:TRADE_SLOT_TRADED] if g) if it is not None]


def room_for(receiver: "WorldSession", incoming: list, leaving: list) -> bool:
    """Assez de place ? Chaque objet recu prend une case, sauf s'il complete une pile ; les objets donnes
    liberent la leur (approximation de Player::CanStoreItems)."""
    inv = receiver.inventory
    need = 0
    for it in incoming:
        stack = max(1, inv.template(it.entry)["stackable"])
        room = sum(stack - x.count for x in inv.items.values() if x.entry == it.entry and x not in leaving
                   and x.slot >= BACKPACK_START and inv.is_storage(x.slot))
        if room < it.count:
            need += 1
    return need <= len(inv.free_slots()) + len(leaving)


async def handle_accept(s: "WorldSession", p: PacketReader):
    state = p.uint32() if p.remaining() >= 4 else 0
    my = s.trade
    if my is None:
        return
    his = my.other()
    trader = my.trader
    my.accepted = True
    if state and state != his.server_state:                # l'autre a change son offre entre-temps
        my.accepted = False
        return
    if distance(s, trader) > TRADE_DISTANCE:
        my.accepted = False
        return await send_status(s, TRADE_STATUS_TARGET_TO_FAR)
    if my.money > s.inventory.money:
        await send_status(s, TRADE_STATUS_CLOSE_WINDOW, result=EQUIP_ERR_NOT_ENOUGH_MONEY)
        return await set_accepted(my, False, crosssend=True)
    if his.money > trader.inventory.money:
        await send_status(trader, TRADE_STATUS_CLOSE_WINDOW, result=EQUIP_ERR_NOT_ENOUGH_MONEY)
        return await set_accepted(his, False, crosssend=True)
    mine, theirs = traded_items(my), traded_items(his)
    if any(not can_be_traded(s, it) for it in mine) or any(not can_be_traded(trader, it) for it in theirs):
        return await send_status(s, TRADE_STATUS_TRADE_CANCELED)
    await send_status(trader, TRADE_STATUS_TRADE_ACCEPT)   # l'autre voit le bouton vert
    if not his.accepted:
        log.info("%s accepte l'echange", s.player.name)
        return
    # Les deux ont accepte : on verifie la place, puis on echange
    if not room_for(s, theirs, mine) or not room_for(trader, mine, theirs):
        full = s if not room_for(s, theirs, mine) else trader
        await send_status(full, TRADE_STATUS_CLOSE_WINDOW, result=EQUIP_ERR_INVENTORY_FULL)
        await send_status(trader if full is s else s, TRADE_STATUS_TRADE_CANCELED)
        s.trade = trader.trade = None
        return
    moved_mine = [(it.entry, it.count) for it in mine]
    moved_theirs = [(it.entry, it.count) for it in theirs]
    for it in mine:
        await s.inventory.remove(it)
    for it in theirs:
        await trader.inventory.remove(it)
    for who, received in ((s, moved_theirs), (trader, moved_mine)):
        for entry, count in received:
            new = await who.inventory.add(entry, count)
            if new:
                await who.inventory.push_result(new, count, from_npc=False)
            await who.quests.on_items_changed(entry, count)
    if my.money or his.money:
        await s.inventory.modify_money(his.money - my.money)
        await trader.inventory.modify_money(my.money - his.money)
    if mine:
        await s.quests.on_items_changed()                  # objets de quete donnes : le compteur baisse
    if theirs:
        await trader.quests.on_items_changed()
    s.trade = trader.trade = None
    await send_status(trader, TRADE_STATUS_TRADE_COMPLETE)
    await send_status(s, TRADE_STATUS_TRADE_COMPLETE)
    log.info("Echange fait : %s donne %s + %d pc, %s donne %s + %d pc", s.player.name, moved_mine, my.money,
             trader.player.name, moved_theirs, his.money)


async def check_distance(s: "WorldSession"):
    """A chaque tour : trop loin l'un de l'autre, l'echange est annule (Player::Update)."""
    td = s.trade
    if td is not None and td.trader.player is not None and distance(s, td.trader) > TRADE_DISTANCE:
        await cancel(s, TRADE_STATUS_TARGET_TO_FAR)
