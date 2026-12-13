"""
L'hotel des ventes (etape 26).

LES MAISONS (AuctionHouse.dbc : id, faction, % de depot, % de commission)
  1 Hurlevent, 2 Alliance, 3 Darnassus, 4 Fossoyeuse, 5 Thunder Bluff, 6 Horde, 7 Flots noirs (neutre).
  Les trois maisons d'une faction partagent les memes encheres ; la maison neutre (Baie-du-Butin, Gadgetzan,
  Long-guet) a les siennes, avec un depot et une commission plus chers. La maison d'un commissaire-priseur se
  deduit de sa faction (AuctionHouseMgr::GetAuctionHouseEntry).

LES PAQUETS
  MSG_AUCTION_HELLO (pnj) -> (pnj, maison)            la fenetre s'ouvre
  CMSG_AUCTION_LIST_ITEMS                             recherche : nom, niveaux, emplacement, classe, sous-classe,
                                                      qualite, « utilisable » -> SMSG_AUCTION_LIST_RESULT (50 par page)
  CMSG_AUCTION_SELL_ITEM (pnj, objet, mise a prix, achat immediat, duree en minutes : 120/480/1440)
                                                      l'objet quitte les sacs, on paie le depot
  CMSG_AUCTION_PLACE_BID (pnj, vente, prix)           encherir, ou acheter tout de suite si prix >= achat immediat
  CMSG_AUCTION_REMOVE_ITEM (pnj, vente)               annuler (l'objet revient par courrier ; s'il y avait une
                                                      enchere, le vendeur paie la commission et l'encherisseur
                                                      est rembourse)
  CMSG_AUCTION_LIST_OWNER_ITEMS / _BIDDER_ITEMS       onglets « Ventes » et « Encheres »
  SMSG_AUCTION_COMMAND_RESULT                         (vente, action, erreur) : « Vente creee », « Enchere placee »...

LE COURRIER FAIT LE RESTE (AuctionHouseMgr)
  - surencheri : l'ancien encherisseur est rembourse par une lettre « Surencheri » ;
  - vendu (fin du temps avec une enchere, ou achat immediat) : l'acheteur recoit l'objet (« Enchere gagnee »),
    le vendeur recoit le prix + son depot - la commission (« Enchere reussie ») ;
  - pas d'enchere a la fin : l'objet revient au vendeur (« Enchere expiree »), le depot est perdu.
  Ces lettres ont le type 2 (MAIL_AUCTION) : l'expediteur est la maison, et le client compose lui-meme
  le sujet et le texte a partir de « objet:0:action » et « acheteur:prix:achat immediat:depot:commission ».

Simplification (comme le courrier) : l'objet mis en vente est garde comme (entree, quantite).
"""
from __future__ import annotations

import logging
import struct
import time
from typing import TYPE_CHECKING

from ..shared.bytebuf import PacketReader
from . import update_fields as F
from .mail import CHECK_COPIED, MAIL_AUCTION, STATIONERY_AUCTION
from .opcodes import Opcode

if TYPE_CHECKING:
    from .session import WorldSession

log = logging.getLogger("world")

AUCTION_STARTED, AUCTION_REMOVED, AUCTION_BID_PLACED = 0, 1, 2
AUCTION_OK, AUCTION_ERR_INVENTORY, AUCTION_ERR_DATABASE, AUCTION_ERR_NOT_ENOUGH_MONEY = 0, 1, 2, 3
AUCTION_ERR_HIGHER_BID, AUCTION_ERR_BID_INCREMENT, AUCTION_ERR_BID_OWN = 5, 7, 10
AUCTION_OUTBIDDED, AUCTION_WON, AUCTION_SUCCESSFUL, AUCTION_EXPIRED = 0, 1, 2, 3
AUCTION_CANCELLED_TO_BIDDER, AUCTION_CANCELED = 4, 5
EQUIP_ERR_ITEM_NOT_FOUND = 23
MIN_AUCTION_TIME = 2 * 3600
MAX_PAGE = 50
MAX_MONEY = 0x7FFFFFFF
UNIT_NPC_FLAG_AUCTIONEER = 0x1000
INVTYPE_CHEST, INVTYPE_ROBE = 5, 20
HOUSE_BY_FACTION = {12: 1, 29: 6, 55: 2, 68: 4, 80: 3, 104: 5, 120: 7, 474: 7, 534: 2, 855: 7}
ALLIANCE_HOUSES, HORDE_HOUSES = (1, 2, 3), (4, 5, 6)

SCHEMA = """
CREATE TABLE IF NOT EXISTS auction (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    houseid     INTEGER NOT NULL,                  -- AuctionHouse.dbc
    item_entry  INTEGER NOT NULL,
    item_count  INTEGER NOT NULL,
    itemowner   INTEGER NOT NULL,
    buyoutprice INTEGER NOT NULL,
    time        INTEGER NOT NULL,                  -- fin de la vente (horodatage unix)
    buyguid     INTEGER NOT NULL DEFAULT 0,
    lastbid     INTEGER NOT NULL DEFAULT 0,
    startbid    INTEGER NOT NULL,
    deposit     INTEGER NOT NULL
)
"""


def house_group(house_id: int) -> int:
    """Les maisons d'une meme faction partagent leurs encheres (0 Alliance, 1 Horde, 2 neutre)."""
    return 0 if house_id in ALLIANCE_HOUSES else 1 if house_id in HORDE_HOUSES else 2


def outbid(bid: int) -> int:
    """AuctionEntry::GetAuctionOutBid : la surenchere minimale, 5 % arrondis."""
    if not bid:
        return 0
    step = bid // 20
    if step < 100:
        step -= step % 5
    else:
        unit = 1
        while step // unit >= 100:
            unit *= 10
        step -= step % unit
    return step or 1


class AuctionManager:
    def __init__(self, server):
        self.server = server
        self.auctions: dict[int, dict] = {}
        self.houses: dict[int, tuple] = {}             # id -> (faction, % depot, % commission)

    @property
    def db(self):
        return self.server.chars

    async def load(self):
        from ..shared.dbc import DBCFile
        for r in DBCFile(self.server.gamedata.path / "AuctionHouse.dbc"):
            self.houses[r[0]] = (r[1], r[2], r[3])
        await self.db.execute(SCHEMA)
        for a in await self.db.query("SELECT * FROM auction"):
            self.auctions[a["id"]] = a
        await self.server.items.load_templates(a["item_entry"] for a in self.auctions.values())
        log.info("%d vente(s) a l'hotel des ventes", len(self.auctions))

    # ------------------------------------------------------------------ outils
    def house_of(self, s: "WorldSession", guid: int) -> int:
        """La maison d'un commissaire-priseur visible et a portee (0 = refuse)."""
        from .gossip import visible_creature
        c = visible_creature(s, guid)
        if c is None or not c.values.get(F.UNIT_NPC_FLAGS) & UNIT_NPC_FLAG_AUCTIONEER:
            return 0
        faction = c.values.get(F.UNIT_FIELD_FACTIONTEMPLATE)
        if faction in HOUSE_BY_FACTION:
            return HOUSE_BY_FACTION[faction]
        ft = self.server.gamedata.faction_templates.get(faction)
        if ft is None:
            return 7
        return 1 if ft[3] & 2 else 6 if ft[3] & 4 else 7     # groupe Alliance / Horde

    def cut(self, a: dict) -> int:
        return self.houses[a["houseid"]][2] * a["lastbid"] // 100

    def deposit(self, house: int, seconds: int, entry: int, count: int) -> int:
        t = self.server.items.templates[entry]
        return t["SellPrice"] * count * (seconds // MIN_AUCTION_TIME) * self.houses[house][1] // 100

    async def result(self, s: "WorldSession", auction_id: int, action: int, error: int, extra: bytes = b""):
        await s.send(Opcode.SMSG_AUCTION_COMMAND_RESULT, struct.pack("<III", auction_id, action, error) + extra)

    def info(self, a: dict) -> bytes:
        """AuctionEntry::BuildAuctionInfo : une ligne de la liste."""
        left = max(0, int(a["time"] - time.time())) * 1000
        return struct.pack("<IIIIIIIQIIIIQI", a["id"], a["item_entry"], 0, 0, 0, a["item_count"], 0, a["itemowner"],
                           a["startbid"], outbid(a["lastbid"]) if a["lastbid"] else 0, a["buyoutprice"], left,
                           a["buyguid"], a["lastbid"])

    async def send_list(self, s: "WorldSession", opcode: int, rows: list, start: int):
        page = rows[start:start + MAX_PAGE]
        data = struct.pack("<I", len(page)) + b"".join(self.info(a) for a in page) + struct.pack("<I", len(rows))
        await s.send(opcode, data)

    async def auction_mail(self, receiver: int, a: dict, action: int, body: str = "", item: tuple = (0, 0),
                           money: int = 0):
        await self.server.mail.send(a["houseid"], receiver, "%d:0:%d" % (a["item_entry"], action), body, item, money,
                                    checked=CHECK_COPIED, stationery=STATIONERY_AUCTION, message_type=MAIL_AUCTION)

    def session(self, guid: int):
        s = self.server.world.sessions.get(guid)
        return s if s is not None and s.player is not None else None

    async def delete(self, a: dict):
        self.auctions.pop(a["id"], None)
        await self.db.execute("DELETE FROM auction WHERE id = ?", (a["id"],))

    # ------------------------------------------------------------------ ouvrir, chercher
    async def hello(self, s: "WorldSession", guid: int):
        house = self.house_of(s, guid)
        if house:
            await s.send(Opcode.MSG_AUCTION_HELLO, struct.pack("<QI", guid, house))

    async def handle_hello(self, s: "WorldSession", p: PacketReader):
        await self.hello(s, p.uint64())

    def usable(self, s: "WorldSession", t: dict) -> bool:
        from .group_loot import can_use
        return can_use(s, t) and t["RequiredLevel"] <= s.player.level

    async def handle_list_items(self, s: "WorldSession", p: PacketReader):
        from .chat import read_cstring
        guid, start = p.uint64(), p.uint32()
        name = read_cstring(p).lower()
        lvl_min, lvl_max = p.uint8(), p.uint8()
        inv_type, item_class, sub_class, quality = p.uint32(), p.uint32(), p.uint32(), p.uint32()
        usable = p.uint8()
        house = self.house_of(s, guid)
        if not house:
            return
        mgr, any_ = self.server.items, 0xFFFFFFFF
        rows = []
        for a in self.auctions.values():
            if house_group(a["houseid"]) != house_group(house):
                continue
            t = mgr.templates.get(a["item_entry"])
            if t is None:
                continue
            if item_class != any_ and t["class"] != item_class:
                continue
            if sub_class != any_ and t["subclass"] != sub_class:
                continue
            if inv_type != any_ and t["InventoryType"] != inv_type and \
                    not (inv_type == INVTYPE_CHEST and t["InventoryType"] == INVTYPE_ROBE):
                continue
            if quality != any_ and t["Quality"] < quality:
                continue
            if (lvl_min and t["RequiredLevel"] < lvl_min) or (lvl_max and t["RequiredLevel"] > lvl_max):
                continue
            if usable and not self.usable(s, t):
                continue
            if name and name not in mgr.localized_name(t, s.locale).lower():
                continue
            rows.append(a)
        await self.send_list(s, Opcode.SMSG_AUCTION_LIST_RESULT, rows, start)

    async def handle_list_owner(self, s: "WorldSession", p: PacketReader):
        guid, start = p.uint64(), p.uint32()
        house = self.house_of(s, guid)
        if house:
            rows = [a for a in self.auctions.values() if a["itemowner"] == s.player.guid
                    and house_group(a["houseid"]) == house_group(house)]
            await self.send_list(s, Opcode.SMSG_AUCTION_OWNER_LIST_RESULT, rows, start)

    async def handle_list_bidder(self, s: "WorldSession", p: PacketReader):
        guid, start = p.uint64(), p.uint32()
        count = p.uint32() if p.remaining() >= 4 else 0
        outbidded = [p.uint32() for _ in range(count) if p.remaining() >= 4]
        house = self.house_of(s, guid)
        if not house:
            return
        rows = [self.auctions[i] for i in outbidded if i in self.auctions]      # surencheries : encore affichees
        rows += [a for a in self.auctions.values() if a["buyguid"] == s.player.guid and a not in rows
                 and house_group(a["houseid"]) == house_group(house)]
        await self.send_list(s, Opcode.SMSG_AUCTION_BIDDER_LIST_RESULT, rows, start)

    # ------------------------------------------------------------------ vendre
    async def handle_sell(self, s: "WorldSession", p: PacketReader):
        from .trade import can_be_traded
        guid, item_guid, bid, buyout, minutes = p.uint64(), p.uint64(), p.uint32(), p.uint32(), p.uint32()
        if not bid or not minutes:
            return
        house = self.house_of(s, guid)
        if not house:
            return
        seconds = minutes * 60
        if seconds not in (MIN_AUCTION_TIME, 4 * MIN_AUCTION_TIME, 12 * MIN_AUCTION_TIME):
            return
        if bid > MAX_MONEY or buyout > MAX_MONEY:
            return await self.result(s, 0, AUCTION_STARTED, AUCTION_ERR_DATABASE)
        it = s.inventory.by_guid(item_guid)
        t = self.server.items.templates.get(it.entry) if it else None
        if it is None or not can_be_traded(s, it) or t["Flags"] & 0x02 or t.get("Duration"):
            return await self.result(s, 0, AUCTION_STARTED, AUCTION_ERR_INVENTORY,
                                     struct.pack("<I", EQUIP_ERR_ITEM_NOT_FOUND))
        deposit = self.deposit(house, seconds, it.entry, it.count)
        if s.inventory.money < deposit:
            return await self.result(s, 0, AUCTION_STARTED, AUCTION_ERR_NOT_ENOUGH_MONEY)
        await s.inventory.modify_money(-deposit)
        entry, count = it.entry, it.count
        await s.inventory.remove(it)
        await s.quests.on_items_changed()
        end = int(time.time()) + seconds
        aid = await self.db.execute("INSERT INTO auction (houseid, item_entry, item_count, itemowner, buyoutprice, time,"
                                    " startbid, deposit) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                                    (house, entry, count, s.player.guid, buyout, end, bid, deposit))
        self.auctions[aid] = {"id": aid, "houseid": house, "item_entry": entry, "item_count": count,
                              "itemowner": s.player.guid, "buyoutprice": buyout, "time": end, "buyguid": 0,
                              "lastbid": 0, "startbid": bid, "deposit": deposit}
        await self.result(s, aid, AUCTION_STARTED, AUCTION_OK)
        log.info("%s met en vente %dx%d (mise %d, achat immediat %d, %d h, depot %d)", s.player.name, count, entry,
                 bid, buyout, seconds // 3600, deposit)

    # ------------------------------------------------------------------ encherir / acheter
    async def handle_bid(self, s: "WorldSession", p: PacketReader):
        guid, aid, price = p.uint64(), p.uint32(), p.uint32()
        if not aid or not price or not self.house_of(s, guid):
            return
        a = self.auctions.get(aid)
        if a is None or a["itemowner"] == s.player.guid:
            return await self.result(s, 0, AUCTION_BID_PLACED, AUCTION_ERR_BID_OWN)
        owner_rows = await self.db.query("SELECT account FROM characters WHERE guid = ?", (a["itemowner"],))
        if owner_rows and owner_rows[0]["account"] == s.account_id:            # pas a ses propres personnages
            return await self.result(s, 0, AUCTION_BID_PLACED, AUCTION_ERR_BID_OWN)
        if price <= a["lastbid"]:
            return await self.result(s, aid, AUCTION_BID_PLACED, AUCTION_ERR_HIGHER_BID,
                                     struct.pack("<QII", a["buyguid"], a["lastbid"], outbid(a["lastbid"])))
        if (price < a["buyoutprice"] or not a["buyoutprice"]) and price < a["lastbid"] + outbid(a["lastbid"]):
            return await self.result(s, aid, AUCTION_BID_PLACED, AUCTION_ERR_BID_INCREMENT)
        if price > s.inventory.money or price < a["startbid"]:
            return
        if a["buyoutprice"] and price > a["buyoutprice"]:
            price = a["buyoutprice"]
        # AuctionEntry::UpdateBid : on paie, l'ancien encherisseur est rembourse par courrier
        if a["buyguid"] == s.player.guid:
            await s.inventory.modify_money(-(price - a["lastbid"]))
        else:
            await s.inventory.modify_money(-price)
            if a["buyguid"]:
                old = self.session(a["buyguid"])
                if old is not None:
                    await old.send(Opcode.SMSG_AUCTION_BIDDER_NOTIFICATION, struct.pack(
                        "<IIQIIIi", a["houseid"], aid, s.player.guid, price, outbid(price), a["item_entry"], 0))
                await self.auction_mail(a["buyguid"], a, AUCTION_OUTBIDDED, money=a["lastbid"])
        a["buyguid"], a["lastbid"] = s.player.guid, price
        await self.result(s, aid, AUCTION_BID_PLACED, AUCTION_OK, struct.pack("<I", 0))
        if price < a["buyoutprice"] or not a["buyoutprice"]:
            await self.db.execute("UPDATE auction SET buyguid = ?, lastbid = ? WHERE id = ?", (s.player.guid, price, aid))
            owner = self.session(a["itemowner"])
            if owner is not None:
                await self.owner_notification(owner, a, sold=False)
            log.info("%s encherit %d pc sur la vente %d", s.player.name, price, aid)
        else:
            log.info("%s achete tout de suite la vente %d pour %d pc", s.player.name, aid, price)
            await self.won(a)

    async def owner_notification(self, owner: "WorldSession", a: dict, sold: bool):
        await owner.send(Opcode.SMSG_AUCTION_OWNER_NOTIFICATION, struct.pack(
            "<IIIQII", a["id"], a["lastbid"], 0 if sold else outbid(a["lastbid"]), 0 if sold else a["buyguid"],
            a["item_entry"], 0))

    async def won(self, a: dict):
        """AuctionBidWinning : l'objet a l'acheteur, l'argent au vendeur (moins la commission, plus le depot)."""
        await self.delete(a)
        cut = self.cut(a)
        owner = self.session(a["itemowner"])
        if owner is not None:
            await self.owner_notification(owner, a, sold=True)
        await self.auction_mail(a["itemowner"], a, AUCTION_SUCCESSFUL,
                                "%16x:%d:%d:%d:%d" % (a["buyguid"], a["lastbid"], a["buyoutprice"], a["deposit"], cut),
                                money=a["lastbid"] + a["deposit"] - cut)
        buyer = self.session(a["buyguid"])
        if buyer is not None:
            await buyer.send(Opcode.SMSG_AUCTION_BIDDER_NOTIFICATION, struct.pack(
                "<IIQIIIi", a["houseid"], a["id"], a["buyguid"], 0, 0, a["item_entry"], 0))
        await self.auction_mail(a["buyguid"], a, AUCTION_WON, "%16x:%d:%d" % (a["itemowner"], a["lastbid"], a["buyoutprice"]),
                                item=(a["item_entry"], a["item_count"]))

    # ------------------------------------------------------------------ annuler, fin des ventes
    async def handle_remove(self, s: "WorldSession", p: PacketReader):
        guid, aid = p.uint64(), p.uint32()
        if not self.house_of(s, guid):
            return
        a = self.auctions.get(aid)
        if a is None or a["itemowner"] != s.player.guid:
            return await self.result(s, 0, AUCTION_REMOVED, AUCTION_ERR_DATABASE)
        if a["lastbid"]:                                   # une enchere : commission, et l'encherisseur est rembourse
            cut = self.cut(a)
            if s.inventory.money < cut:
                return
            buyer = self.session(a["buyguid"])
            if buyer is not None:
                await buyer.send(Opcode.SMSG_AUCTION_REMOVED_NOTIFICATION, struct.pack("<III", aid, a["item_entry"], 0))
            await self.auction_mail(a["buyguid"], a, AUCTION_CANCELLED_TO_BIDDER, money=a["lastbid"])
            await s.inventory.modify_money(-cut)
        await self.auction_mail(s.player.guid, a, AUCTION_CANCELED, item=(a["item_entry"], a["item_count"]))
        await self.result(s, aid, AUCTION_REMOVED, AUCTION_OK)
        await self.delete(a)
        log.info("%s annule la vente %d", s.player.name, aid)

    async def tick(self, now: float):
        """AuctionHouseObject::Update : les ventes terminees (une fois par seconde suffit)."""
        t = time.time()
        if t < getattr(self, "_next", 0):
            return
        self._next = t + 1
        for a in [a for a in self.auctions.values() if a["time"] <= t]:
            if a["lastbid"]:
                await self.won(a)
            else:
                await self.delete(a)
                owner = self.session(a["itemowner"])
                if owner is not None:
                    await self.owner_notification(owner, a, sold=False)
                await self.auction_mail(a["itemowner"], a, AUCTION_EXPIRED, item=(a["item_entry"], a["item_count"]))
