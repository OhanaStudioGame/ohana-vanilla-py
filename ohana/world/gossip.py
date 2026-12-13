"""
Dialogues (gossip), textes des PNJ et vendeurs.

CLIC DROIT SUR UN PNJ
  - PNJ avec le drapeau "dialogue" : le client envoie CMSG_GOSSIP_HELLO ; on repond
    SMSG_GOSSIP_MESSAGE = un numero de texte + la liste des choix (+ les quetes, plus tard).
  - Le texte lui-meme n'est pas dans ce paquet : le client le demande avec CMSG_NPC_TEXT_QUERY
    (et le garde dans WDB/npccache.wdb).
  - Un choix -> CMSG_GOSSIP_SELECT_OPTION : sous-menu, boutique, (maitre de classe, aubergiste...
    pas encore).

LES TABLES DE CMANGOS
  creature_template.GossipMenuId  -> gossip_menu (texte du menu) + gossip_menu_option (les choix)
  gossip_menu_option.menu_id = 0  -> choix par defaut, pour tous les PNJ (ex. "Je voudrais acheter...")
  npc_text / npc_text_broadcast_text + broadcast_text -> les textes, avec leurs traductions
  npc_vendor (+ npc_vendor_template)                  -> ce que vend un PNJ

Les conditions (condition_id) sont evaluees par conditions.py (classe, niveau, quete...).
"""
from __future__ import annotations

import logging
import struct
from typing import TYPE_CHECKING

from ..shared.bytebuf import PacketReader, PacketWriter
from . import chat
from .creatures import LOCALE_INDEX
from .opcodes import Opcode

if TYPE_CHECKING:
    from .session import WorldSession

log = logging.getLogger("world")

DEFAULT_GOSSIP_MESSAGE = 0xFFFFFF
GOSSIP_OPTION_GOSSIP, GOSSIP_OPTION_VENDOR, GOSSIP_OPTION_TRAINER, GOSSIP_OPTION_UNLEARNTALENTS = 1, 3, 5, 16
GOSSIP_OPTION_BANKER, GOSSIP_OPTION_PETITIONER, GOSSIP_OPTION_TABARDDESIGNER, GOSSIP_OPTION_AUCTIONEER = 9, 10, 11, 13
GOSSIP_OPTION_BATTLEFIELD = 12
SUPPORTED_OPTIONS = {GOSSIP_OPTION_GOSSIP, GOSSIP_OPTION_VENDOR, GOSSIP_OPTION_TRAINER, GOSSIP_OPTION_UNLEARNTALENTS,
                     GOSSIP_OPTION_PETITIONER, GOSSIP_OPTION_TABARDDESIGNER, GOSSIP_OPTION_AUCTIONEER,
                     GOSSIP_OPTION_BANKER, GOSSIP_OPTION_BATTLEFIELD}
MAX_VENDOR_ITEMS = 255
INVENTORY_SLOT_BAG_0 = 255

BUY_ERR_CANT_FIND_ITEM, BUY_ERR_NOT_ENOUGH_MONEY, BUY_ERR_CANT_CARRY_MORE = 0, 2, 8
SELL_ERR_CANT_FIND_ITEM, SELL_ERR_CANT_SELL_ITEM = 1, 2
DEFAULT_TEXT = {"frFR": "Salutations, $N.", "deDE": "Seid gegrüßt, $N.", "esES": "Saludos, $N."}


async def safe_query_one(db, sql, args):
    """Certaines tables (broadcast_text...) n'existent pas dans toutes les versions de la base :
    une table absente ne doit pas faire planter la session."""
    try:
        return await db.query_one(sql, args)
    except Exception as e:
        log.debug("Requete ignoree (%s) : %s", e.__class__.__name__, e)
        return None


def read_guid(p: PacketReader) -> int:
    return p.uint32() | (p.uint32() << 32)


def visible_creature(s: "WorldSession", guid: int):
    """La creature doit exister et etre visible du joueur (pas de commerce a l'autre bout du monde)."""
    if guid not in s.visible_creatures:
        return None
    return s.server.world.creatures.by_guid.get(guid)


# ---------------------------------------------------------------------- menus
async def build_menu(s: "WorldSession", menu_id: int, npc_flags: int, top_level: bool, template: dict | None = None):
    db, loc = s.server.world_db, LOCALE_INDEX.get(s.locale)
    loc_cols = ", l.option_text_loc%d AS loc_text, l.box_text_loc%d AS loc_box" % (loc, loc) if loc else ""
    sql = ("SELECT o.*%s FROM gossip_menu_option o LEFT JOIN locales_gossip_menu_option l"
           " ON l.menu_id = o.menu_id AND l.id = o.id WHERE o.menu_id = %%s ORDER BY o.id"
           % loc_cols)
    rows = await db.query(sql, (menu_id,))
    if not rows and top_level:                                    # pas de choix propres : les choix par defaut
        rows = await db.query(sql, (0,))
    options = []
    for r in rows:
        if r["option_id"] not in SUPPORTED_OPTIONS or not (r["npc_option_npcflag"] & npc_flags):
            continue
        if not await s.server.conditions.check(r["condition_id"], s):     # ex. « seulement pour les mages »
            continue
        if r["option_id"] in (GOSSIP_OPTION_TRAINER, GOSSIP_OPTION_UNLEARNTALENTS):
            from .trainers import is_trainer_of
            if template is None or not is_trainer_of(template, s):        # un maitre mage n'entraine que les mages
                continue
        text = (r.get("loc_text") or r["option_text"] or "").strip()
        if not text and r.get("option_broadcast_text"):
            text = await broadcast_text(s, r["option_broadcast_text"])
        options.append({"icon": r["option_icon"], "coded": r["box_coded"], "text": text,
                        "type": r["option_id"], "action": r["action_menu_id"]})
    # Le texte : la DERNIERE ligne de gossip_menu dont la condition est remplie (comme CMaNGOS)
    text_id = DEFAULT_GOSSIP_MESSAGE
    for r in await db.query("SELECT text_id, condition_id FROM gossip_menu WHERE entry = %s", (menu_id,)):
        if await s.server.conditions.check(r["condition_id"], s):
            text_id = r["text_id"]
    return text_id, options


async def send_menu(s: "WorldSession", guid: int, menu_id: int, top_level: bool):
    c = visible_creature(s, guid)
    if c is None:
        return
    t = s.server.world.creatures.templates[c.entry]
    text_id, options = await build_menu(s, menu_id, t["NpcFlags"], top_level, t)
    s.gossip = (guid, options)
    w = PacketWriter().uint64(guid).uint32(text_id).uint32(len(options))
    for i, o in enumerate(options):
        w.uint32(i).uint8(o["icon"]).uint8(o["coded"]).cstring(o["text"])
    from .quests import quest_menu_entries
    entries = await quest_menu_entries(s, c.entry) if top_level else []
    w.uint32(len(entries))                                        # les quetes, sous les choix de dialogue
    for quest, icon, level, title in entries:
        w.uint32(quest).uint32(icon).uint32(level & 0xFFFFFFFF).cstring(title)
    await s.send(Opcode.SMSG_GOSSIP_MESSAGE, w.data())
    log.info("%s parle a %s (menu %d, texte %d, %d choix)", s.player.name,
             s.server.world.creatures.localized_names(c.entry, s.locale)[0], menu_id, text_id, len(options))


async def handle_gossip_hello(s: "WorldSession", p: PacketReader):
    guid = read_guid(p)
    c = visible_creature(s, guid)
    if c is None:
        return
    menu_id = s.server.world.creatures.templates[c.entry]["GossipMenuId"]
    await send_menu(s, guid, menu_id, top_level=True)


async def handle_gossip_select(s: "WorldSession", p: PacketReader):
    guid, index = read_guid(p), p.uint32()
    if not s.gossip or s.gossip[0] != guid or index >= len(s.gossip[1]):
        return
    option = s.gossip[1][index]
    if option["type"] == GOSSIP_OPTION_VENDOR:
        await s.send(Opcode.SMSG_GOSSIP_COMPLETE)
        await send_vendor_list(s, guid)
    elif option["type"] == GOSSIP_OPTION_UNLEARNTALENTS:
        await s.send(Opcode.SMSG_GOSSIP_COMPLETE)
        from .talents import ask_wipe
        await ask_wipe(s, guid)
    elif option["type"] == GOSSIP_OPTION_PETITIONER:         # maitre des guildes : la charte
        await s.send(Opcode.SMSG_GOSSIP_COMPLETE)
        await s.server.guilds.send_petition_list(s, guid)
    elif option["type"] == GOSSIP_OPTION_BANKER:             # banquier (etape 27)
        await s.send(Opcode.SMSG_GOSSIP_COMPLETE)
        from .bank import show_bank
        await show_bank(s, guid)
    elif option["type"] == GOSSIP_OPTION_AUCTIONEER:         # commissaire-priseur
        await s.send(Opcode.SMSG_GOSSIP_COMPLETE)
        await s.server.auctions.hello(s, guid)
    elif option["type"] == GOSSIP_OPTION_TABARDDESIGNER:     # le dessinateur de tabards
        await s.send(Opcode.SMSG_GOSSIP_COMPLETE)
        await s.server.guilds.tabard_vendor(s, guid)
    elif option["type"] == GOSSIP_OPTION_BATTLEFIELD:        # maitre de guerre (etape 30)
        await s.send(Opcode.SMSG_GOSSIP_COMPLETE)
        await s.server.battlegrounds.hello(s, guid)
    elif option["type"] == GOSSIP_OPTION_TRAINER:
        await s.send(Opcode.SMSG_GOSSIP_COMPLETE)
        from .trainers import send_trainer_list
        await send_trainer_list(s, guid)
    elif option["type"] == GOSSIP_OPTION_GOSSIP and option["action"] > 0:
        await send_menu(s, guid, option["action"], top_level=False)
    else:
        await s.send(Opcode.SMSG_GOSSIP_COMPLETE)


# ---------------------------------------------------------------------- textes
async def broadcast_text(s: "WorldSession", text_id: int) -> str:
    db = s.server.world_db
    row = await safe_query_one(db, "SELECT Text, Text1 FROM broadcast_text WHERE Id = %s", (text_id,))
    if row is None:
        return ""
    loc = await safe_query_one(db, "SELECT Text_lang, Text1_lang FROM broadcast_text_locale WHERE Id = %s"
                               " AND Locale = %s", (text_id, s.locale))
    if loc and (loc["Text_lang"] or loc["Text1_lang"]):
        return loc["Text_lang"] or loc["Text1_lang"]
    return row["Text"] or row["Text1"] or ""


async def load_npc_text(s: "WorldSession", text_id: int) -> list[dict] | None:
    """Les 8 variantes d'un texte : probabilite, texte (homme), texte (femme), langue, 3 emotes."""
    db, loc = s.server.world_db, LOCALE_INDEX.get(s.locale)
    row = await db.query_one("SELECT * FROM npc_text WHERE ID = %s", (text_id,))
    if row is not None:
        locs = await safe_query_one(db, "SELECT * FROM locales_npc_text WHERE entry = %s", (text_id,)) if loc else None
        out = []
        for i in range(8):
            t0, t1 = row["text%d_0" % i] or "", row["text%d_1" % i] or ""
            if locs:
                t0 = locs.get("Text%d_0_loc%d" % (i, loc)) or t0
                t1 = locs.get("Text%d_1_loc%d" % (i, loc)) or t1
            out.append({"prob": row["prob%d" % i], "t0": t0, "t1": t1, "lang": row["lang%d" % i],
                        "emotes": [(row["em%d_%d" % (i, 2 * j)], row["em%d_%d" % (i, 2 * j + 1)]) for j in range(3)]})
        return out
    row = await safe_query_one(db, "SELECT * FROM npc_text_broadcast_text WHERE Id = %s", (text_id,))
    if row is None:
        return None
    out = []
    for i in range(8):
        bid = row["BroadcastTextId%d" % i]
        bt = await safe_query_one(db, "SELECT * FROM broadcast_text WHERE Id = %s", (bid,)) if bid else None
        if bt is None:
            out.append({"prob": row["Prob%d" % i], "t0": "", "t1": "", "lang": 0, "emotes": [(0, 0)] * 3})
            continue
        t0, t1 = bt["Text"] or "", bt["Text1"] or ""
        lt = await safe_query_one(db, "SELECT Text_lang, Text1_lang FROM broadcast_text_locale WHERE Id = %s"
                                  " AND Locale = %s", (bid, s.locale))
        if lt:
            t0, t1 = lt["Text_lang"] or t0, lt["Text1_lang"] or t1
        out.append({"prob": row["Prob%d" % i], "t0": t0, "t1": t1, "lang": bt["LanguageID"],
                    "emotes": [(bt["EmoteDelay%d" % j], bt["EmoteID%d" % j]) for j in (1, 2, 3)]})
    return out


async def handle_npc_text_query(s: "WorldSession", p: PacketReader):
    text_id = p.uint32()
    options = await load_npc_text(s, text_id)
    w = PacketWriter().uint32(text_id)
    if options is None:                                            # texte inconnu ou texte par defaut
        default = DEFAULT_TEXT.get(s.locale, "Greetings $N")
        for _ in range(8):
            w.float(0).cstring(default).cstring(default).uint32(0)
            for _ in range(3):
                w.uint32(0).uint32(0)
    else:
        for o in options:
            # La vraie langue : depuis l'etape 8 le joueur a ses competences de langue, le client
            # ne brouille plus que les langues qu'il ne connait pas (un humain qui lit du darnassien...)
            w.float(o["prob"]).cstring(o["t0"] or o["t1"]).cstring(o["t1"] or o["t0"]).uint32(o["lang"])
            for delay, emote in o["emotes"]:
                w.uint32(delay).uint32(emote)
    await s.send(Opcode.SMSG_NPC_TEXT_UPDATE, w.data())


# ---------------------------------------------------------------------- vendeurs
async def vendor_items(s: "WorldSession", entry: int) -> list[dict]:
    t = s.server.world.creatures.templates[entry]
    db = s.server.world_db
    rows = await db.query("SELECT item, maxcount, condition_id FROM npc_vendor WHERE entry = %s"
                          " ORDER BY slot, item", (entry,))
    if t["VendorTemplateId"]:
        rows += await db.query("SELECT item, maxcount, condition_id FROM npc_vendor_template WHERE entry = %s"
                               " ORDER BY slot, item", (t["VendorTemplateId"],))
    rows = [r for r in rows if await s.server.conditions.check(r["condition_id"], s)]
    await s.server.items.load_templates(r["item"] for r in rows)
    return [r for r in rows if r["item"] in s.server.items.templates][:MAX_VENDOR_ITEMS]


async def send_vendor_list(s: "WorldSession", guid: int):
    c = visible_creature(s, guid)
    if c is None:
        return
    items = await vendor_items(s, c.entry)
    s.vendor = (guid, items)
    tpl = s.server.items.templates
    w = PacketWriter().uint64(guid).uint8(len(items))
    if not items:
        w.uint8(0)                                                 # "Ce marchand n'a rien a vendre"
    for i, r in enumerate(items):
        t = tpl[r["item"]]
        w.uint32(i + 1).uint32(r["item"]).uint32(t["displayid"])
        w.uint32(0xFFFFFFFF if r["maxcount"] <= 0 else r["maxcount"])   # stock (illimite ici)
        w.uint32(t["BuyPrice"]).uint32(t["MaxDurability"]).uint32(t["BuyCount"])
    await s.send(Opcode.SMSG_LIST_INVENTORY, w.data())
    log.info("%s ouvre la boutique (%d articles)", s.player.name, len(items))


async def handle_list_inventory(s: "WorldSession", p: PacketReader):
    await send_vendor_list(s, read_guid(p))


async def buy(s: "WorldSession", guid: int, entry: int, count: int):
    async def fail(slot: int, reason: int):
        await s.send(Opcode.SMSG_BUY_FAILED, struct.pack("<QIB", guid, slot + 1, reason))

    if not s.vendor or s.vendor[0] != guid:
        return await fail(-1, BUY_ERR_CANT_FIND_ITEM)
    slot = next((i for i, r in enumerate(s.vendor[1]) if r["item"] == entry), None)
    if slot is None:
        return await fail(-1, BUY_ERR_CANT_FIND_ITEM)
    t = s.server.items.templates[entry]
    count = max(1, count)
    price, total = t["BuyPrice"] * count, max(1, t["BuyCount"]) * count
    inv = s.inventory
    if inv.money < price:
        return await fail(slot, BUY_ERR_NOT_ENOUGH_MONEY)
    if not inv.can_store(entry, total):
        return await fail(slot, BUY_ERR_CANT_CARRY_MORE)
    await inv.modify_money(-price)
    it = await inv.add(entry, total)
    await s.send(Opcode.SMSG_BUY_ITEM, struct.pack("<QIII", guid, slot + 1, 0xFFFFFFFF, total))
    if it:
        await inv.push_result(it, total)
    log.info("%s achete %d x %d pour %d pc", s.player.name, total, entry, price)
    await s.quests.on_items_changed(entry, total)


async def handle_buy_item(s: "WorldSession", p: PacketReader):
    guid, entry, count = read_guid(p), p.uint32(), p.uint8()
    await buy(s, guid, entry, count)


async def handle_buy_item_in_slot(s: "WorldSession", p: PacketReader):
    guid, entry = read_guid(p), p.uint32()
    read_guid(p)                                                   # sac vise
    p.uint8()                                                      # case visee (on choisit nous-memes)
    await buy(s, guid, entry, p.uint8())


async def handle_sell_item(s: "WorldSession", p: PacketReader):
    vendor_guid, item_g, count = read_guid(p), read_guid(p), p.uint8()

    async def fail(reason: int):
        await s.send(Opcode.SMSG_SELL_ITEM, struct.pack("<QQB", vendor_guid, item_g, reason))

    if visible_creature(s, vendor_guid) is None:
        return await fail(SELL_ERR_CANT_FIND_ITEM)
    it = s.inventory.by_guid(item_g)
    if it is None or not s.inventory.is_storage(it.slot):          # seulement ce qui est dans les sacs
        return await fail(SELL_ERR_CANT_FIND_ITEM)
    t = s.server.items.templates[it.entry]
    if not t["SellPrice"]:
        return await fail(SELL_ERR_CANT_SELL_ITEM)
    count = it.count if count == 0 or count > it.count else count
    await s.inventory.remove(it, count)
    await s.inventory.modify_money(t["SellPrice"] * count)
    log.info("%s vend %d x %d pour %d pc", s.player.name, count, it.entry, t["SellPrice"] * count)
    await s.quests.on_items_changed()


# ---------------------------------------------------------------------- commande .argent
async def command_money(s: "WorldSession", args: list[str]):
    try:
        gold = float(args[0].replace(",", ".")) if args else 10.0
    except ValueError:
        return await chat.system_message(s, "Usage : .argent <pieces d'or>  (ex. .argent 5)")
    await s.inventory.modify_money(int(gold * 10000))
    m = s.inventory.money
    await chat.system_message(s, "Tu as maintenant %d po %d pa %d pc." % (m // 10000, m // 100 % 100, m % 100))
