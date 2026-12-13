"""
Le courrier (etape 25).

LA BOITE AUX LETTRES
  Un gameobject de type 19. Clic droit : le client ouvre la fenetre et demande la liste,
  CMSG_GET_MAIL_LIST (guid de la boite) -> SMSG_MAIL_LIST_RESULT. Toutes les actions passent le guid de la boite :
  le serveur verifie qu'on est bien devant une boite aux lettres (WorldSession::CheckMailBox).

ENVOYER (CMSG_SEND_MAIL)
  boite, destinataire, objet du message, texte, papier a lettres, objet joint, argent, contre-remboursement.
  Affranchissement : 30 pc. Pas a soi-meme, pas a l'autre faction, 100 lettres au plus par boite.
  Un objet joint quitte les sacs tout de suite ; s'il part vers un autre compte, la lettre met une heure
  a arriver (reglable : mail_delivery_delay dans config.toml). Reponse : SMSG_SEND_MAIL_RESULT (id, action, erreur).
  Le destinataire connecte recoit SMSG_RECEIVED_MAIL : l'icone de lettre apparait pres de la mini-carte.

LIRE ET VIDER UNE LETTRE
  CMSG_MAIL_MARK_AS_READ, CMSG_ITEM_TEXT_QUERY (le texte), CMSG_MAIL_TAKE_MONEY, CMSG_MAIL_TAKE_ITEM
  (contre-remboursement : on paie, et l'argent part a l'expediteur par une autre lettre),
  CMSG_MAIL_RETURN_TO_SENDER, CMSG_MAIL_DELETE, CMSG_MAIL_CREATE_TEXT_ITEM (« Copier » : une Lettre (8383)
  dans les sacs, qu'on peut relire). MSG_QUERY_NEXT_MAIL_TIME : y a-t-il une lettre non lue ?

DUREE DE VIE
  30 jours (3 avec contre-remboursement). Une lettre expiree qui contient un objet ou de l'argent revient a
  l'expediteur ; sinon elle est effacee.

Simplification : l'objet joint est garde comme (entree, quantite) ; on recree un objet neuf a l'arrivee.
"""
from __future__ import annotations

import logging
import struct
import time
from typing import TYPE_CHECKING

from ..shared.bytebuf import PacketReader, PacketWriter
from . import update_fields as F
from .opcodes import Opcode

if TYPE_CHECKING:
    from .session import WorldSession

log = logging.getLogger("world")

MAIL_SEND, MAIL_MONEY_TAKEN, MAIL_ITEM_TAKEN, MAIL_RETURNED_TO_SENDER, MAIL_DELETED, MAIL_MADE_PERMANENT = range(6)
MAIL_OK, MAIL_ERR_EQUIP_ERROR, MAIL_ERR_CANNOT_SEND_TO_SELF, MAIL_ERR_NOT_ENOUGH_MONEY = 0, 1, 2, 3
MAIL_ERR_RECIPIENT_NOT_FOUND, MAIL_ERR_NOT_YOUR_TEAM, MAIL_ERR_INTERNAL_ERROR = 4, 5, 6
MAIL_ERR_RECIPIENT_CAP_REACHED, MAIL_ERR_MAIL_ATTACHMENT_INVALID = 15, 19
CHECK_READ, CHECK_RETURNED, CHECK_COPIED, CHECK_COD_PAYMENT, CHECK_HAS_BODY = 0x01, 0x02, 0x04, 0x08, 0x10
MAIL_NORMAL, MAIL_AUCTION = 0, 2                  # une lettre de l'hotel des ventes : l'expediteur est la maison
STATIONERY_AUCTION = 62
POSTAGE = 30
DAY = 86400
MAX_MAILS = 100
MAX_INBOX_CLIENT = 50
GO_TYPE_MAILBOX = 19
LETTER_ITEM = 8383                                  # « Lettre » : copie permanente d'un courrier
EQUIP_ERR_INVENTORY_FULL = 50

SCHEMA = """
CREATE TABLE IF NOT EXISTS mail (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    message_type INTEGER NOT NULL DEFAULT 0,
    stationery   INTEGER NOT NULL DEFAULT 41,
    sender       INTEGER NOT NULL,
    receiver     INTEGER NOT NULL,
    subject      TEXT NOT NULL DEFAULT '',
    text_id      INTEGER NOT NULL DEFAULT 0,      -- item_text.id (0 = pas de texte)
    item_entry   INTEGER NOT NULL DEFAULT 0,
    item_count   INTEGER NOT NULL DEFAULT 0,
    money        INTEGER NOT NULL DEFAULT 0,
    cod          INTEGER NOT NULL DEFAULT 0,
    checked      INTEGER NOT NULL DEFAULT 0,
    deliver_time INTEGER NOT NULL,
    expire_time  INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_mail_receiver ON mail(receiver);
CREATE TABLE IF NOT EXISTS item_text (
    id   INTEGER PRIMARY KEY AUTOINCREMENT,
    text TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS item_text_link (       -- Lettre copiee d'un courrier -> son texte
    item    INTEGER PRIMARY KEY,
    text_id INTEGER NOT NULL
);
"""


class MailManager:
    def __init__(self, server):
        self.server = server

    @property
    def db(self):
        return self.server.chars

    def delivery_delay(self) -> int:
        return int(self.server.wcfg.get("mail_delivery_delay", 3600))

    async def load(self):
        for stmt in SCHEMA.split(";"):
            if stmt.strip():
                await self.db.execute(stmt)
        for r in await self.db.query("SELECT item, text_id FROM item_text_link"):
            self.server.items.letter_texts[r["item"]] = r["text_id"]

    # ------------------------------------------------------------------ outils
    async def result(self, s: "WorldSession", mail_id: int, action: int, error: int, extra: bytes = b""):
        await s.send(Opcode.SMSG_SEND_MAIL_RESULT, struct.pack("<III", mail_id, action, error) + extra)

    def mailbox_ok(self, s: "WorldSession", guid: int) -> bool:
        gos = self.server.gameobjects
        go = gos.usable(s, guid)
        return go is not None and gos.templates[go.entry]["type"] == GO_TYPE_MAILBOX

    async def mail(self, s: "WorldSession", mail_id: int) -> dict | None:
        rows = await self.db.query("SELECT * FROM mail WHERE id = ? AND receiver = ?", (mail_id, s.player.guid))
        m = rows[0] if rows else None
        return m if m and m["deliver_time"] <= time.time() else None

    async def send(self, sender: int, receiver: int, subject: str, text: str = "", item: tuple = (0, 0),
                   money: int = 0, cod: int = 0, checked: int = 0, delay: int = 0, stationery: int = 41,
                   text_id: int = 0, message_type: int = MAIL_NORMAL) -> int:
        """MailDraft::SendMailTo : la lettre est ecrite en base ; le destinataire connecte est prevenu."""
        if text and not text_id:
            text_id = await self.db.execute("INSERT INTO item_text (text) VALUES (?)", (text,))
        now = int(time.time())
        expire = (3 if cod else 30) * DAY
        mail_id = await self.db.execute(
            "INSERT INTO mail (message_type, stationery, sender, receiver, subject, text_id, item_entry, item_count,"
            " money, cod, checked, deliver_time, expire_time) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (message_type, stationery, sender, receiver, subject, text_id, item[0], item[1], money, cod,
             checked | (CHECK_HAS_BODY if text_id else 0), now + delay, now + delay + expire))
        r = self.server.world.sessions.get(receiver)
        if r is not None and r.player is not None and not delay:
            await r.send(Opcode.SMSG_RECEIVED_MAIL, struct.pack("<I", 0))
        return mail_id

    async def tick(self, now: float):
        """Les lettres retardees (objet joint) qui arrivent : on previent le destinataire connecte."""
        t = int(time.time())
        last = getattr(self, "_last", t)
        self._last = t
        if t == last:
            return
        for r in await self.db.query("SELECT DISTINCT receiver FROM mail WHERE deliver_time > ? AND deliver_time <= ?",
                                     (last, t)):
            s = self.server.world.sessions.get(r["receiver"])
            if s is not None and s.player is not None:
                await s.send(Opcode.SMSG_RECEIVED_MAIL, struct.pack("<I", 0))

    async def unread(self, s: "WorldSession") -> int:
        rows = await self.db.query("SELECT COUNT(*) AS n FROM mail WHERE receiver = ? AND deliver_time <= ?"
                                   " AND (checked & 1) = 0", (s.player.guid, int(time.time())))
        return rows[0]["n"]

    async def on_login(self, s: "WorldSession"):
        if await self.unread(s):
            await s.send(Opcode.SMSG_RECEIVED_MAIL, struct.pack("<I", 0))

    async def expire(self, receiver: int):
        """Lettres perimees : retour a l'expediteur (objet ou argent) ou effacement."""
        now = int(time.time())
        for m in await self.db.query("SELECT * FROM mail WHERE receiver = ? AND expire_time <= ?", (receiver, now)):
            await self.db.execute("DELETE FROM mail WHERE id = ?", (m["id"],))
            if (m["item_entry"] or m["money"]) and not m["checked"] & CHECK_RETURNED and m["sender"] \
                    and m["message_type"] == MAIL_NORMAL:
                await self.send(m["receiver"], m["sender"], m["subject"], item=(m["item_entry"], m["item_count"]),
                                money=m["money"], checked=CHECK_RETURNED, text_id=m["text_id"])

    # ------------------------------------------------------------------ envoyer
    async def handle_send(self, s: "WorldSession", p: PacketReader):
        from .chat import read_cstring
        from .groups import team
        from .trade import can_be_traded
        mailbox = p.uint64()
        receiver, subject, body = read_cstring(p), read_cstring(p), read_cstring(p)
        stationery = p.uint32()
        p.uint32()
        item_guid, money, cod = p.uint64(), p.uint32(), p.uint32()
        if not self.mailbox_ok(s, mailbox) or not receiver:
            return
        rows = await self.db.query("SELECT guid, race, account FROM characters WHERE name = ?", (receiver,))
        if not rows:
            return await self.result(s, 0, MAIL_SEND, MAIL_ERR_RECIPIENT_NOT_FOUND)
        rc = rows[0]
        if rc["guid"] == s.player.guid:
            return await self.result(s, 0, MAIL_SEND, MAIL_ERR_CANNOT_SEND_TO_SELF)
        if money and cod:                                   # pas d'argent dans un contre-remboursement
            return await self.result(s, 0, MAIL_SEND, MAIL_ERR_INTERNAL_ERROR)
        if s.inventory.money < money + POSTAGE:
            return await self.result(s, 0, MAIL_SEND, MAIL_ERR_NOT_ENOUGH_MONEY)
        count = await self.db.query("SELECT COUNT(*) AS n FROM mail WHERE receiver = ?", (rc["guid"],))
        if count[0]["n"] > MAX_MAILS:
            return await self.result(s, 0, MAIL_SEND, MAIL_ERR_RECIPIENT_CAP_REACHED)
        if team(rc["race"]) != team(s.player.race):
            return await self.result(s, 0, MAIL_SEND, MAIL_ERR_NOT_YOUR_TEAM)
        it = None
        if item_guid:
            it = s.inventory.by_guid(item_guid)
            t = self.server.items.templates.get(it.entry) if it else None
            if it is None or not can_be_traded(s, it) or (t and (t.get("Duration") or t["Flags"] & 0x02)):
                return await self.result(s, 0, MAIL_SEND, MAIL_ERR_MAIL_ATTACHMENT_INVALID)   # lie, conjure, limite
        await self.result(s, 0, MAIL_SEND, MAIL_OK)
        await s.inventory.modify_money(-(money + POSTAGE))
        attached = (0, 0)
        if it is not None:
            attached = (it.entry, it.count)
            await s.inventory.remove(it)
            await s.quests.on_items_changed()
        delay = self.delivery_delay() if it is not None and rc["account"] != s.account_id else 0
        await self.send(s.player.guid, rc["guid"], subject, body, attached, money, cod,
                        0 if body else CHECK_COPIED, delay, stationery or 41)
        log.info("%s envoie une lettre a %s (%r, objet %s, %d pc, CR %d pc%s)", s.player.name, receiver, subject,
                 attached, money, cod, ", arrive dans %d s" % delay if delay else "")

    # ------------------------------------------------------------------ la liste
    async def handle_get_list(self, s: "WorldSession", p: PacketReader):
        if not self.mailbox_ok(s, p.uint64()):
            return
        await self.expire(s.player.guid)
        now = time.time()
        mails = await self.db.query("SELECT * FROM mail WHERE receiver = ? AND deliver_time <= ? ORDER BY id DESC",
                                    (s.player.guid, int(now)))
        mails = mails[:MAX_INBOX_CLIENT]
        await self.server.items.load_templates(m["item_entry"] for m in mails)
        w = PacketWriter().uint8(len(mails))
        for m in mails:
            w.uint32(m["id"]).uint8(m["message_type"])
            if m["message_type"] == MAIL_NORMAL:
                w.uint64(m["sender"])                      # un joueur
            else:
                w.uint32(m["sender"])                      # l'hotel des ventes (AuctionHouse.dbc)
            w.cstring(m["subject"]).uint32(m["text_id"]).uint32(0).uint32(m["stationery"])
            t = self.server.items.templates.get(m["item_entry"])
            dur = t["MaxDurability"] if t else 0
            w.uint32(m["item_entry"]).uint32(0).uint32(0).uint32(0).uint8(m["item_count"])
            w.uint32(0).uint32(dur).uint32(dur)
            w.uint32(m["money"]).uint32(m["cod"]).uint32(m["checked"])
            w.float((m["expire_time"] - now) / DAY).uint32(0)
        await s.send(Opcode.SMSG_MAIL_LIST_RESULT, w.data())

    async def handle_next_mail_time(self, s: "WorldSession", p: PacketReader):
        await s.send(Opcode.MSG_QUERY_NEXT_MAIL_TIME, struct.pack("<f", 0.0 if await self.unread(s) else -86400.0))

    async def handle_item_text(self, s: "WorldSession", p: PacketReader):
        """CMSG_ITEM_TEXT_QUERY : le texte d'une lettre (dans la boite, ou une Lettre copiee dans les sacs)."""
        text_id = p.uint32()
        rows = await self.db.query("SELECT text FROM item_text WHERE id = ?", (text_id,))
        await s.send(Opcode.SMSG_ITEM_TEXT_QUERY_RESPONSE, struct.pack("<I", text_id) +
                     (rows[0]["text"] if rows else "").encode() + b"\0")

    # ------------------------------------------------------------------ actions sur une lettre
    async def handle_mark_read(self, s: "WorldSession", p: PacketReader):
        mailbox, mail_id = p.uint64(), p.uint32()
        if self.mailbox_ok(s, mailbox):
            await self.db.execute("UPDATE mail SET checked = checked | 1 WHERE id = ? AND receiver = ?",
                                  (mail_id, s.player.guid))

    async def handle_take_money(self, s: "WorldSession", p: PacketReader):
        mailbox, mail_id = p.uint64(), p.uint32()
        m = await self.mail(s, mail_id) if self.mailbox_ok(s, mailbox) else None
        if m is None:
            return await self.result(s, mail_id, MAIL_MONEY_TAKEN, MAIL_ERR_INTERNAL_ERROR)
        await self.result(s, mail_id, MAIL_MONEY_TAKEN, MAIL_OK)
        await s.inventory.modify_money(m["money"])
        await self.db.execute("UPDATE mail SET money = 0 WHERE id = ?", (mail_id,))

    async def handle_take_item(self, s: "WorldSession", p: PacketReader):
        mailbox, mail_id = p.uint64(), p.uint32()
        m = await self.mail(s, mail_id) if self.mailbox_ok(s, mailbox) else None
        if m is None or not m["item_entry"]:
            return await self.result(s, mail_id, MAIL_ITEM_TAKEN, MAIL_ERR_INTERNAL_ERROR)
        if s.inventory.money < m["cod"]:
            return await self.result(s, mail_id, MAIL_ITEM_TAKEN, MAIL_ERR_NOT_ENOUGH_MONEY)
        entry, count = m["item_entry"], m["item_count"]
        await self.server.items.load_templates([entry])
        if not s.inventory.can_store(entry, count):
            return await self.result(s, mail_id, MAIL_ITEM_TAKEN, MAIL_ERR_EQUIP_ERROR,
                                     struct.pack("<I", EQUIP_ERR_INVENTORY_FULL))
        if m["cod"]:                                       # contre-remboursement : l'argent part a l'expediteur
            await s.inventory.modify_money(-m["cod"])
            await self.send(s.player.guid, m["sender"], m["subject"], money=m["cod"], checked=CHECK_COD_PAYMENT)
        await self.db.execute("UPDATE mail SET item_entry = 0, item_count = 0, cod = 0 WHERE id = ?", (mail_id,))
        it = await s.inventory.add(entry, count)
        await self.result(s, mail_id, MAIL_ITEM_TAKEN, MAIL_OK, struct.pack("<II", it.low if it else 0, count))
        if it:
            await s.inventory.push_result(it, count, from_npc=False)
        await s.quests.on_items_changed(entry, count)

    async def handle_return(self, s: "WorldSession", p: PacketReader):
        mailbox, mail_id = p.uint64(), p.uint32()
        m = await self.mail(s, mail_id) if self.mailbox_ok(s, mailbox) else None
        if m is None:
            return await self.result(s, mail_id, MAIL_RETURNED_TO_SENDER, MAIL_ERR_INTERNAL_ERROR)
        await self.db.execute("DELETE FROM mail WHERE id = ?", (mail_id,))
        if m["message_type"] == MAIL_NORMAL and m["sender"]:
            await self.send(s.player.guid, m["sender"], m["subject"], item=(m["item_entry"], m["item_count"]),
                            money=m["money"], checked=CHECK_RETURNED, text_id=m["text_id"])
        await self.result(s, mail_id, MAIL_RETURNED_TO_SENDER, MAIL_OK)
        log.info("%s renvoie la lettre %d", s.player.name, mail_id)

    async def handle_delete(self, s: "WorldSession", p: PacketReader):
        mailbox, mail_id = p.uint64(), p.uint32()
        if not self.mailbox_ok(s, mailbox):
            return
        m = await self.mail(s, mail_id)
        if m is not None and m["cod"]:                     # on ne jette pas un contre-remboursement : on le renvoie
            return await self.result(s, mail_id, MAIL_DELETED, MAIL_ERR_INTERNAL_ERROR)
        await self.db.execute("DELETE FROM mail WHERE id = ? AND receiver = ?", (mail_id, s.player.guid))
        await self.result(s, mail_id, MAIL_DELETED, MAIL_OK)

    async def handle_create_text_item(self, s: "WorldSession", p: PacketReader):
        """« Copier » : une Lettre (8383) dans les sacs, qui garde le texte (ITEM_FIELD_ITEM_TEXT_ID)."""
        mailbox, mail_id = p.uint64(), p.uint32()
        m = await self.mail(s, mail_id) if self.mailbox_ok(s, mailbox) else None
        if m is None or not m["text_id"]:
            return await self.result(s, mail_id, MAIL_MADE_PERMANENT, MAIL_ERR_INTERNAL_ERROR)
        await self.server.items.load_templates([LETTER_ITEM])
        if LETTER_ITEM not in self.server.items.templates or not s.inventory.can_store(LETTER_ITEM, 1):
            return await self.result(s, mail_id, MAIL_MADE_PERMANENT, MAIL_ERR_EQUIP_ERROR,
                                     struct.pack("<I", EQUIP_ERR_INVENTORY_FULL))
        it = await s.inventory.add(LETTER_ITEM, 1)
        await self.db.execute("INSERT OR REPLACE INTO item_text_link VALUES (?, ?)", (it.low, m["text_id"]))
        self.server.items.letter_texts[it.low] = m["text_id"]
        it.values.set_uint32(F.ITEM_FIELD_ITEM_TEXT_ID, m["text_id"])
        it.values.set_uint64(F.ITEM_FIELD_CREATOR, m["sender"])
        from .update import values_update_packet
        await s.send(Opcode.SMSG_UPDATE_OBJECT, values_update_packet(
            it.guid, it.values, [F.ITEM_FIELD_ITEM_TEXT_ID, F.ITEM_FIELD_CREATOR, F.ITEM_FIELD_CREATOR + 1]))
        await self.db.execute("UPDATE mail SET checked = checked | 4 WHERE id = ?", (mail_id,))
        await self.result(s, mail_id, MAIL_MADE_PERMANENT, MAIL_OK)
        await s.inventory.push_result(it, 1, from_npc=False)
