"""
Une connexion d'un client au serveur de monde.

Format d'un paquet :
  client -> serveur : [taille: uint16 big-endian][opcode: uint32 LE][contenu]
  serveur -> client : [taille: uint16 big-endian][opcode: uint16 LE][contenu]
  ("taille" compte l'opcode + le contenu, pas les 2 octets de taille eux-memes)

Deroulement :
  1. le serveur envoie SMSG_AUTH_CHALLENGE (une graine aleatoire), en clair
  2. le client repond CMSG_AUTH_SESSION : compte + preuve SHA1 calculee avec la cle de session K
  3. le serveur verifie la preuve, active le chiffrement des en-tetes, repond SMSG_AUTH_RESPONSE
  4. ecran des personnages : CMSG_CHAR_ENUM / CHAR_CREATE / CHAR_DELETE
"""
from __future__ import annotations

import asyncio
import logging
import os
import struct
import time
import unicodedata

from ..auth import srp6
from ..shared.bytebuf import PacketReader, PacketWriter
from . import bank, casting, chat, equipment, gossip, loot, mounts, quests, spells, talents, trade, trainers
from .addons import build_addon_info, parse_addons
from .crypt import HeaderCrypt
from .opcodes import Opcode, opcode_name
from .player import Player, build_player_values
from . import update_fields as F
from .creatures import LOCALE_INDEX
from .inventory import Inventory, InvItem
from .items import EQUIPMENT_END, INVTYPE_AMMO
from .update import (UPDATEFLAG_ALL, UPDATEFLAG_HAS_POSITION, UPDATEFLAG_LIVING, UPDATEFLAG_SELF,
                     create_block, pack_guid, update_packets, values_update_packet)
from .update_fields import TYPEID_PLAYER, UNIT_FIELD_BYTES_1

log = logging.getLogger("world")

# Codes de reponse (ResponseCodes de CMaNGOS Classic)
AUTH_OK = 0x0C
AUTH_FAILED = 0x0D
AUTH_VERSION_MISMATCH = 0x14
AUTH_UNKNOWN_ACCOUNT = 0x15
AUTH_BANNED = 0x1C

CHAR_CREATE_SUCCESS = 0x2E
CHAR_CREATE_ERROR = 0x2F
CHAR_CREATE_FAILED = 0x30
CHAR_CREATE_NAME_IN_USE = 0x31
CHAR_CREATE_ACCOUNT_LIMIT = 0x35
CHAR_DELETE_SUCCESS = 0x39
CHAR_DELETE_FAILED = 0x3A
CHAR_LOGIN_NO_CHARACTER = 0x05   # CharLoginFailReasons (SMSG_CHARACTER_LOGIN_FAILED)
CHAR_NAME_NO_NAME = 0x43
CHAR_NAME_TOO_SHORT = 0x44
CHAR_NAME_TOO_LONG = 0x45
CHAR_NAME_INVALID_CHARACTER = 0x46

MAX_CHARACTERS = 10
SUPPORTED_BUILDS = (5875, 6005, 6141)
EQUIPMENT_SLOTS = 20       # 19 emplacements d'equipement + le 1er sac, affiches a l'ecran de selection



def time_bit_fields(t: float) -> int:
    """Date et heure compactees dans 32 bits, format attendu par SMSG_LOGIN_SETTIMESPEED."""
    lt = time.localtime(t)
    return ((lt.tm_year - 2000) << 24 | (lt.tm_mon - 1) << 20 | (lt.tm_mday - 1) << 14
            | ((lt.tm_wday + 1) % 7) << 11 | lt.tm_hour << 6 | lt.tm_min)


def normalize_name(raw: str) -> tuple[str | None, int]:
    """Comme CMaNGOS : 1re lettre en majuscule, le reste en minuscules, lettres uniquement."""
    name = raw.strip()
    if not name:
        return None, CHAR_NAME_NO_NAME
    if len(name) < 2:
        return None, CHAR_NAME_TOO_SHORT
    if len(name) > 12:
        return None, CHAR_NAME_TOO_LONG
    if not all(unicodedata.category(ch).startswith("L") for ch in name):
        return None, CHAR_NAME_INVALID_CHARACTER
    return name[0].upper() + name[1:].lower(), 0


class WorldSession:
    def __init__(self, server, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        self.server = server
        self.reader = reader
        self.writer = writer
        self.ip = (writer.get_extra_info("peername") or ("?",))[0]
        self.seed = int.from_bytes(os.urandom(4), "little")
        self.crypt: HeaderCrypt | None = None
        self.account_id = 0
        self.account = ""
        self.gmlevel = 0
        self.player: Player | None = None
        self.visible: set[int] = set()              # guids des joueurs que je vois
        self.visible_creatures: set[int] = set()    # guids des creatures que je vois
        self.visible_gos: set[int] = set()          # guids des gameobjects que je vois
        self.go_dyn_flags: dict[int, int] = {}      # objets de quete : actives ou non pour moi
        self.trade = None                           # echange en cours (trade.TradeData)
        self.locale = "enUS"
        self.inventory = Inventory(self)
        self.gossip = None                          # (guid du PNJ, choix du menu affiche)
        self.skills = []                            # [(competence, palier, valeur, max)]
        self.known_spells = set()
        self.proficiency = (0, 0)                   # masques des sous-classes d'armes et d'armures
        # combat (etape 10)
        self.attacking = 0                          # guid de la creature attaquee
        self.swing = 0.0                            # ms avant le prochain coup
        self.notinrange = False
        self.combat_until = 0.0
        self.regen_at = 0.0
        self.aggro_at = 0.0
        self.dead = False
        self.quests = quests.QuestLog(self)
        # sorts (etape 15)
        self.casting = None                         # incantation en cours (casting.Cast)
        self.next_swing = 0                         # sort qui remplacera le prochain coup (Frappe heroique...)
        self.cooldowns: dict[int, float] = {}       # sort -> fin de la recharge
        self.category_cooldowns: dict[int, float] = {}
        self.gcd_until = 0.0                        # recharge globale (1,5 s)
        self.combo_points = 0
        self.combo_target = 0
        self.talent_reset_cost = 0                  # prix du dernier oubli des talents (en pieces de cuivre)
        self.bind = None                            # point de foyer : (carte, zone, x, y, z)
        self.looting = 0                            # guid du corps dont la fenetre de butin est ouverte
        self.vendor = None                          # (guid du PNJ, articles de la boutique ouverte)
        self.opcode = 0                             # opcode du paquet en cours de traitement
        self.transfer = None                        # teleportation lointaine en cours (etape 28)
        self.duel = None                            # duel en cours ou demande (etape 29, duel.Duel)
        self.bg_arriving = 0                        # camp, pendant le chargement d'un champ de bataille (etape 30)
        self._last_vis_check = (0.0, None)
        self.handlers = {
            Opcode.CMSG_PING: self.handle_ping,
            Opcode.CMSG_CHAR_ENUM: self.handle_char_enum,
            Opcode.CMSG_CHAR_CREATE: self.handle_char_create,
            Opcode.CMSG_CHAR_DELETE: self.handle_char_delete,
            Opcode.CMSG_PLAYER_LOGIN: self.handle_player_login,
            Opcode.CMSG_NAME_QUERY: self.handle_name_query,
            Opcode.CMSG_QUERY_TIME: self.handle_query_time,
            Opcode.CMSG_ZONEUPDATE: self.handle_zone_update,
            Opcode.CMSG_LOGOUT_REQUEST: self.handle_logout_request,
            Opcode.CMSG_MESSAGECHAT: lambda p: chat.handle_messagechat(self, p),
            Opcode.CMSG_STANDSTATECHANGE: self.handle_standstate,
            Opcode.CMSG_CREATURE_QUERY: self.handle_creature_query,
            Opcode.CMSG_ITEM_QUERY_SINGLE: self.handle_item_query,
            Opcode.CMSG_GOSSIP_HELLO: lambda p: gossip.handle_gossip_hello(self, p),
            Opcode.CMSG_SET_ACTION_BUTTON: lambda p: spells.handle_set_action_button(self, p),
            Opcode.CMSG_ATTACKSWING: lambda p: self.server.combat.handle_attack_swing(self, p),
            Opcode.CMSG_ATTACKSTOP: lambda p: self.server.combat.handle_attack_stop(self, p),
            Opcode.CMSG_REPOP_REQUEST: lambda p: self.server.combat.handle_repop_request(self, p),
            Opcode.CMSG_QUESTGIVER_STATUS_QUERY: lambda p: quests.handle_status_query(self, p),
            Opcode.CMSG_QUESTGIVER_HELLO: lambda p: quests.handle_questgiver_hello(self, p),
            Opcode.CMSG_QUESTGIVER_QUERY_QUEST: lambda p: quests.handle_query_quest(self, p),
            Opcode.CMSG_QUESTGIVER_ACCEPT_QUEST: lambda p: quests.handle_accept_quest(self, p),
            Opcode.CMSG_QUESTGIVER_COMPLETE_QUEST: lambda p: quests.handle_complete_quest(self, p),
            Opcode.CMSG_QUESTGIVER_REQUEST_REWARD: lambda p: quests.handle_request_reward(self, p),
            Opcode.CMSG_QUESTGIVER_CHOOSE_REWARD: lambda p: quests.handle_choose_reward(self, p),
            Opcode.CMSG_QUESTGIVER_CANCEL: lambda p: quests.handle_cancel(self, p),
            Opcode.CMSG_QUESTLOG_REMOVE_QUEST: lambda p: quests.handle_remove_quest(self, p),
            Opcode.CMSG_QUEST_QUERY: lambda p: quests.handle_quest_query(self, p),
            Opcode.CMSG_LOOT: lambda p: loot.handle_loot(self, p),
            Opcode.CMSG_LOOT_MONEY: lambda p: loot.handle_loot_money(self, p),
            Opcode.CMSG_AUTOSTORE_LOOT_ITEM: lambda p: loot.handle_autostore_loot_item(self, p),
            Opcode.CMSG_LOOT_RELEASE: lambda p: loot.handle_loot_release(self, p),
            Opcode.CMSG_SWAP_INV_ITEM: lambda p: equipment.handle_swap_inv_item(self, p),
            Opcode.CMSG_SWAP_ITEM: lambda p: equipment.handle_swap_item(self, p),
            Opcode.CMSG_AUTOEQUIP_ITEM: lambda p: equipment.handle_autoequip_item(self, p),
            Opcode.CMSG_AUTOSTORE_BAG_ITEM: lambda p: equipment.handle_autostore_bag_item(self, p),
            Opcode.CMSG_SPLIT_ITEM: lambda p: equipment.handle_split_item(self, p),
            Opcode.CMSG_DESTROYITEM: lambda p: equipment.handle_destroy_item(self, p),
            Opcode.CMSG_CAST_SPELL: lambda p: casting.handle_cast_spell(self, p),
            Opcode.CMSG_CANCEL_CAST: lambda p: casting.handle_cancel_cast(self, p),
            Opcode.CMSG_CANCEL_AURA: lambda p: casting.handle_cancel_aura(self, p),
            Opcode.CMSG_USE_ITEM: lambda p: casting.handle_use_item(self, p),
            Opcode.CMSG_TRAINER_LIST: lambda p: trainers.handle_trainer_list(self, p),
            Opcode.CMSG_TRAINER_BUY_SPELL: lambda p: trainers.handle_buy_spell(self, p),
            Opcode.CMSG_LEARN_TALENT: lambda p: talents.handle_learn_talent(self, p),
            Opcode.CMSG_FORCE_RUN_SPEED_CHANGE_ACK: lambda p: mounts.handle_speed_ack(self, p),
            Opcode.CMSG_GROUP_INVITE: lambda p: self.server.groups.handle_invite(self, p),
            Opcode.CMSG_BANKER_ACTIVATE: lambda p: bank.handle_banker_activate(self, p),
            Opcode.CMSG_AREATRIGGER: lambda p: self.server.instances.handle_area_trigger(self, p),
            Opcode.CMSG_DUEL_ACCEPTED: lambda p: self.server.duels.handle_accepted(self, p),
            Opcode.CMSG_BATTLEMASTER_HELLO: lambda p: self.server.battlegrounds.handle_hello(self, p),
            Opcode.CMSG_BATTLEFIELD_LIST: lambda p: self.server.battlegrounds.handle_list(self, p),
            Opcode.CMSG_BATTLEMASTER_JOIN: lambda p: self.server.battlegrounds.handle_join(self, p),
            Opcode.CMSG_BATTLEFIELD_PORT: lambda p: self.server.battlegrounds.handle_port(self, p),
            Opcode.CMSG_BATTLEFIELD_STATUS: lambda p: self.server.battlegrounds.handle_status(self, p),
            Opcode.CMSG_LEAVE_BATTLEFIELD: lambda p: self.server.battlegrounds.handle_leave(self, p),
            Opcode.MSG_PVP_LOG_DATA: lambda p: self.server.battlegrounds.handle_pvp_log(self, p),
            Opcode.MSG_BATTLEGROUND_PLAYER_POSITIONS: lambda p: self.server.battlegrounds.handle_positions(self, p),
            Opcode.CMSG_AREA_SPIRIT_HEALER_QUERY: lambda p: self.server.battlegrounds.handle_spirit_healer(self, p),
            Opcode.CMSG_AREA_SPIRIT_HEALER_QUEUE: lambda p: self.server.battlegrounds.handle_spirit_healer(self, p),
            Opcode.CMSG_DUEL_CANCELLED: lambda p: self.server.duels.handle_cancelled(self, p),
            Opcode.MSG_MOVE_WORLDPORT_ACK: self.handle_worldport_ack,
            Opcode.CMSG_RESET_INSTANCES: lambda p: self.server.instances.handle_reset_instances(self, p),
            Opcode.CMSG_BUY_BANK_SLOT: lambda p: bank.handle_buy_bank_slot(self, p),
            Opcode.CMSG_AUTOBANK_ITEM: lambda p: bank.handle_autobank_item(self, p),
            Opcode.CMSG_AUTOSTORE_BANK_ITEM: lambda p: bank.handle_autostore_bank_item(self, p),
            Opcode.MSG_AUCTION_HELLO: lambda p: self.server.auctions.handle_hello(self, p),
            Opcode.CMSG_AUCTION_LIST_ITEMS: lambda p: self.server.auctions.handle_list_items(self, p),
            Opcode.CMSG_AUCTION_LIST_OWNER_ITEMS: lambda p: self.server.auctions.handle_list_owner(self, p),
            Opcode.CMSG_AUCTION_LIST_BIDDER_ITEMS: lambda p: self.server.auctions.handle_list_bidder(self, p),
            Opcode.CMSG_AUCTION_SELL_ITEM: lambda p: self.server.auctions.handle_sell(self, p),
            Opcode.CMSG_AUCTION_PLACE_BID: lambda p: self.server.auctions.handle_bid(self, p),
            Opcode.CMSG_AUCTION_REMOVE_ITEM: lambda p: self.server.auctions.handle_remove(self, p),
            Opcode.CMSG_SEND_MAIL: lambda p: self.server.mail.handle_send(self, p),
            Opcode.CMSG_GET_MAIL_LIST: lambda p: self.server.mail.handle_get_list(self, p),
            Opcode.CMSG_ITEM_TEXT_QUERY: lambda p: self.server.mail.handle_item_text(self, p),
            Opcode.CMSG_MAIL_TAKE_MONEY: lambda p: self.server.mail.handle_take_money(self, p),
            Opcode.CMSG_MAIL_TAKE_ITEM: lambda p: self.server.mail.handle_take_item(self, p),
            Opcode.CMSG_MAIL_MARK_AS_READ: lambda p: self.server.mail.handle_mark_read(self, p),
            Opcode.CMSG_MAIL_RETURN_TO_SENDER: lambda p: self.server.mail.handle_return(self, p),
            Opcode.CMSG_MAIL_DELETE: lambda p: self.server.mail.handle_delete(self, p),
            Opcode.CMSG_MAIL_CREATE_TEXT_ITEM: lambda p: self.server.mail.handle_create_text_item(self, p),
            Opcode.MSG_QUERY_NEXT_MAIL_TIME: lambda p: self.server.mail.handle_next_mail_time(self, p),
            Opcode.CMSG_GUILD_QUERY: lambda p: self.server.guilds.handle_query(self, p),
            Opcode.CMSG_GUILD_INVITE: lambda p: self.server.guilds.handle_invite(self, p),
            Opcode.CMSG_GUILD_ACCEPT: lambda p: self.server.guilds.handle_accept(self, p),
            Opcode.CMSG_GUILD_DECLINE: lambda p: self.server.guilds.handle_decline(self, p),
            Opcode.CMSG_GUILD_INFO: lambda p: self.server.guilds.handle_info(self, p),
            Opcode.CMSG_GUILD_ROSTER: lambda p: self.server.guilds.handle_roster(self, p),
            Opcode.CMSG_GUILD_PROMOTE: lambda p: self.server.guilds.handle_promote(self, p),
            Opcode.CMSG_GUILD_DEMOTE: lambda p: self.server.guilds.handle_demote(self, p),
            Opcode.CMSG_GUILD_LEAVE: lambda p: self.server.guilds.handle_leave(self, p),
            Opcode.CMSG_GUILD_REMOVE: lambda p: self.server.guilds.handle_remove(self, p),
            Opcode.CMSG_GUILD_DISBAND: lambda p: self.server.guilds.handle_disband(self, p),
            Opcode.CMSG_GUILD_LEADER: lambda p: self.server.guilds.handle_leader(self, p),
            Opcode.CMSG_GUILD_MOTD: lambda p: self.server.guilds.handle_motd(self, p),
            Opcode.CMSG_GUILD_INFO_TEXT: lambda p: self.server.guilds.handle_info_text(self, p),
            Opcode.CMSG_GUILD_SET_PUBLIC_NOTE: lambda p: self.server.guilds.handle_note(self, p),
            Opcode.CMSG_GUILD_SET_OFFICER_NOTE: lambda p: self.server.guilds.handle_officer_note(self, p),
            Opcode.CMSG_GUILD_RANK: lambda p: self.server.guilds.handle_rank(self, p),
            Opcode.CMSG_GUILD_ADD_RANK: lambda p: self.server.guilds.handle_add_rank(self, p),
            Opcode.CMSG_GUILD_DEL_RANK: lambda p: self.server.guilds.handle_del_rank(self, p),
            Opcode.MSG_SAVE_GUILD_EMBLEM: lambda p: self.server.guilds.handle_save_emblem(self, p),
            Opcode.CMSG_PETITION_SHOWLIST: lambda p: self.server.guilds.handle_petition_showlist(self, p),
            Opcode.CMSG_PETITION_BUY: lambda p: self.server.guilds.handle_petition_buy(self, p),
            Opcode.CMSG_PETITION_SHOW_SIGNATURES: lambda p: self.server.guilds.handle_show_signatures(self, p),
            Opcode.CMSG_PETITION_QUERY: lambda p: self.server.guilds.handle_petition_query(self, p),
            Opcode.CMSG_OFFER_PETITION: lambda p: self.server.guilds.handle_offer_petition(self, p),
            Opcode.CMSG_PETITION_SIGN: lambda p: self.server.guilds.handle_petition_sign(self, p),
            Opcode.MSG_PETITION_DECLINE: lambda p: self.server.guilds.handle_petition_decline(self, p),
            Opcode.CMSG_TURN_IN_PETITION: lambda p: self.server.guilds.handle_turn_in(self, p),
            Opcode.CMSG_INITIATE_TRADE: lambda p: trade.handle_initiate(self, p),
            Opcode.CMSG_BEGIN_TRADE: lambda p: trade.handle_begin(self, p),
            Opcode.CMSG_BUSY_TRADE: lambda p: trade.handle_busy(self, p),
            Opcode.CMSG_IGNORE_TRADE: lambda p: trade.handle_ignore(self, p),
            Opcode.CMSG_ACCEPT_TRADE: lambda p: trade.handle_accept(self, p),
            Opcode.CMSG_UNACCEPT_TRADE: lambda p: trade.handle_unaccept(self, p),
            Opcode.CMSG_CANCEL_TRADE: lambda p: trade.handle_cancel(self, p),
            Opcode.CMSG_SET_TRADE_ITEM: lambda p: trade.handle_set_item(self, p),
            Opcode.CMSG_CLEAR_TRADE_ITEM: lambda p: trade.handle_clear_item(self, p),
            Opcode.CMSG_SET_TRADE_GOLD: lambda p: trade.handle_set_gold(self, p),
            Opcode.CMSG_LOOT_ROLL: lambda p: self.server.group_loot.handle_roll(self, p),
            Opcode.CMSG_LOOT_MASTER_GIVE: lambda p: self.server.group_loot.handle_master_give(self, p),
            Opcode.CMSG_GAMEOBJECT_QUERY: lambda p: self.server.gameobjects.handle_query(self, p),
            Opcode.CMSG_GAMEOBJ_USE: lambda p: self.server.gameobjects.handle_use(self, p),
            Opcode.CMSG_PAGE_TEXT_QUERY: lambda p: self.server.gameobjects.handle_page_text_query(self, p),
            Opcode.CMSG_GROUP_ACCEPT: lambda p: self.server.groups.handle_accept(self, p),
            Opcode.CMSG_GROUP_DECLINE: lambda p: self.server.groups.handle_decline(self, p),
            Opcode.CMSG_GROUP_UNINVITE: lambda p: self.server.groups.handle_uninvite(self, p),
            Opcode.CMSG_GROUP_UNINVITE_GUID: lambda p: self.server.groups.handle_uninvite_guid(self, p),
            Opcode.CMSG_GROUP_SET_LEADER: lambda p: self.server.groups.handle_set_leader(self, p),
            Opcode.CMSG_LOOT_METHOD: lambda p: self.server.groups.handle_loot_method(self, p),
            Opcode.CMSG_GROUP_DISBAND: lambda p: self.server.groups.handle_disband(self, p),
            Opcode.CMSG_GROUP_RAID_CONVERT: lambda p: self.server.groups.handle_raid_convert(self, p),
            Opcode.CMSG_GROUP_CHANGE_SUB_GROUP: lambda p: self.server.groups.handle_change_subgroup(self, p),
            Opcode.CMSG_GROUP_SWAP_SUB_GROUP: lambda p: self.server.groups.handle_swap_subgroup(self, p),
            Opcode.CMSG_GROUP_ASSISTANT_LEADER: lambda p: self.server.groups.handle_assistant(self, p),
            Opcode.MSG_RAID_READY_CHECK: lambda p: self.server.groups.handle_ready_check(self, p),
            Opcode.MSG_RAID_TARGET_UPDATE: lambda p: self.server.groups.handle_target_icon(self, p),
            Opcode.MSG_MINIMAP_PING: lambda p: self.server.groups.handle_minimap_ping(self, p),
            Opcode.MSG_RANDOM_ROLL: lambda p: self.server.groups.handle_random_roll(self, p),
            Opcode.CMSG_REQUEST_RAID_INFO: lambda p: self.server.groups.handle_raid_info(self, p),
            Opcode.CMSG_REQUEST_PARTY_MEMBER_STATS: lambda p: self.server.groups.handle_request_stats(self, p),
            Opcode.MSG_TALENT_WIPE_CONFIRM: lambda p: talents.handle_wipe_confirm(self, p),
            Opcode.CMSG_GOSSIP_SELECT_OPTION: lambda p: gossip.handle_gossip_select(self, p),
            Opcode.CMSG_NPC_TEXT_QUERY: lambda p: gossip.handle_npc_text_query(self, p),
            Opcode.CMSG_LIST_INVENTORY: lambda p: gossip.handle_list_inventory(self, p),
            Opcode.CMSG_BUY_ITEM: lambda p: gossip.handle_buy_item(self, p),
            Opcode.CMSG_BUY_ITEM_IN_SLOT: lambda p: gossip.handle_buy_item_in_slot(self, p),
            Opcode.CMSG_SELL_ITEM: lambda p: gossip.handle_sell_item(self, p),
        }
        # Tous les MSG_MOVE_* envoyes par le client ont le meme contenu : on suit la position du joueur
        for op in Opcode:
            if op.name.startswith("MSG_MOVE_") and op.name not in ("MSG_MOVE_WORLDPORT_ACK", "MSG_MOVE_TELEPORT_ACK"):
                self.handlers[op] = self.handle_movement

    # ------------------------------------------------------------------ reseau
    async def send(self, opcode: int, payload: bytes = b""):
        if self.writer.is_closing():
            return
        header = bytearray(struct.pack(">H", len(payload) + 2) + struct.pack("<H", opcode))
        if self.crypt:
            self.crypt.encrypt(header)
        # chiffrement + ecriture sans "await" entre les deux : l'ordre des en-tetes est garanti
        # meme quand plusieurs joueurs envoient des paquets a cette session en meme temps
        self.writer.write(bytes(header) + payload)
        try:
            await self.writer.drain()
        except ConnectionError:
            return
        if opcode not in (Opcode.SMSG_PONG,) and not Opcode(opcode).name.startswith("MSG_MOVE_"):
            log.debug("-> %s (%d octets)", opcode_name(opcode), len(payload))

    async def read_packet(self) -> tuple[int, bytes]:
        header = bytearray(await self.reader.readexactly(6))
        if self.crypt:
            self.crypt.decrypt(header)
        size = struct.unpack(">H", header[:2])[0]
        opcode = struct.unpack("<I", header[2:])[0]
        if size < 4 or size > 0x2800:
            raise ConnectionError("en-tete invalide (taille %d)" % size)
        payload = await self.reader.readexactly(size - 4)
        return opcode, payload

    async def run(self):
        log.debug("Connexion de %s", self.ip)
        try:
            await self.send(Opcode.SMSG_AUTH_CHALLENGE, struct.pack("<I", self.seed))
            opcode, payload = await asyncio.wait_for(self.read_packet(), 30)
            if opcode != Opcode.CMSG_AUTH_SESSION or not await self.handle_auth_session(payload):
                return
            while True:
                opcode, payload = await asyncio.wait_for(self.read_packet(), 120)
                handler = self.handlers.get(opcode)
                if handler is None:
                    log.debug("<- %s ignore (%d octets)", opcode_name(opcode), len(payload))
                    continue
                if handler != self.handle_movement:
                    log.debug("<- %s", opcode_name(opcode))
                self.opcode = opcode
                await handler(PacketReader(payload))
        except (asyncio.IncompleteReadError, ConnectionError, asyncio.TimeoutError):
            pass
        except Exception:
            log.exception("Erreur avec %s (%s)", self.account or self.ip, self.ip)
        finally:
            if self.player:
                await trade.cancel(self, trade.TRADE_STATUS_TARGET_LOGOUT, sendback=False)
                await self.server.battlegrounds.on_logout(self)     # hors de la file / de la partie
                await self.save_player()
                self.server.auras.by_unit.pop(self.player.guid, None)     # les auras ne sont pas sauvegardees
                await self.server.world.remove(self)
                await self.server.groups.on_logout(self)
                await self.server.guilds.on_logout(self)
            self.writer.close()
            if self.account:
                log.info("%s s'est deconnecte", self.account)

    # ------------------------------------------------------------------ authentification
    async def handle_auth_session(self, payload: bytes) -> bool:
        p = PacketReader(payload)
        build = p.uint32()
        p.uint32()                                  # identifiant du serveur (inutilise)
        end = payload.index(b"\0", p.pos)
        account = payload[p.pos:end].decode("utf-8", "replace").upper()
        p.pos = end + 1
        client_seed = p.uint32()
        digest = p.bytes(20)
        addons = parse_addons(payload[p.pos:])

        if build not in SUPPORTED_BUILDS:
            await self.send(Opcode.SMSG_AUTH_RESPONSE, bytes([AUTH_VERSION_MISMATCH]))
            return False

        row = await self.server.realmd.query_one(
            "SELECT a.id, a.gmlevel, a.sessionkey, a.locale,"
            " (SELECT COUNT(*) FROM account_banned WHERE account_id = a.id AND active = 1"
            "    AND (expires_at = banned_at OR expires_at > UNIX_TIMESTAMP())) AS banned"
            " FROM account a WHERE a.username = %s", (account,))
        if row is None:
            await self.send(Opcode.SMSG_AUTH_RESPONSE, bytes([AUTH_UNKNOWN_ACCOUNT]))
            return False
        if row["banned"]:
            await self.send(Opcode.SMSG_AUTH_RESPONSE, bytes([AUTH_BANNED]))
            return False
        key_hex = row["sessionkey"] or ""
        if len(key_hex) != 80:                      # pas de cle valide : le compte ne s'est pas authentifie
            await self.send(Opcode.SMSG_AUTH_RESPONSE, bytes([AUTH_FAILED]))
            return False

        # La cle K, telle que l'a enregistree le serveur d'authentification (etape 1)
        K = srp6.to_le(int(key_hex, 16), 40)
        expected = srp6.sha1(account.encode(), struct.pack("<I", 0), struct.pack("<I", client_seed),
                             struct.pack("<I", self.seed), K)
        if expected != digest:
            log.warning("Preuve de session invalide pour %s", account)
            await self.send(Opcode.SMSG_AUTH_RESPONSE, bytes([AUTH_FAILED]))
            return False

        self.account_id, self.account, self.gmlevel = row["id"], account, row["gmlevel"]
        self.locale = row["locale"] or "enUS"
        self.crypt = HeaderCrypt(K)                 # a partir d'ici, les en-tetes sont chiffres

        if addons:
            await self.send(Opcode.SMSG_ADDON_INFO, build_addon_info(addons))
        await self.send(Opcode.SMSG_AUTH_RESPONSE,
                        PacketWriter().uint8(AUTH_OK).uint32(0).uint8(0).uint32(0).data())
        # Tutoriels deja vus (8 x 32 bits). Tout a 1 = aucune bulle d'aide ; on les enregistrera plus tard.
        await self.send(Opcode.SMSG_TUTORIAL_FLAGS, struct.pack("<8I", *([0xFFFFFFFF] * 8)))
        await self.server.realmd.execute(
            "INSERT INTO account_logons (accountId, ip, loginTime, loginSource) VALUES (%s, %s, NOW(), 1)",
            (self.account_id, self.ip))
        log.info("\x1b[92m%s est connecte au monde\x1b[0m (%d addon(s))", account, len(addons))
        return True

    async def handle_ping(self, p: PacketReader):
        ping = p.uint32()
        await self.send(Opcode.SMSG_PONG, struct.pack("<I", ping))

    # ------------------------------------------------------------------ ecran des personnages
    async def handle_char_enum(self, p: PacketReader):
        chars = (await self.server.chars.list_for_account(self.account_id))[:MAX_CHARACTERS]
        # Equipement visible de chaque personnage (emplacements 0 a 19)
        gear: dict[int, dict[int, int]] = {}
        for it in await self.server.chars.equipped_items([c["guid"] for c in chars]):
            gear.setdefault(it["owner"], {})[it["slot"]] = it["entry"]
        await self.server.items.load_templates(e for g in gear.values() for e in g.values())
        w = PacketWriter().uint8(len(chars))
        for c in chars:
            w.uint64(c["guid"])
            w.cstring(c["name"])
            w.uint8(c["race"]).uint8(c["class"]).uint8(c["gender"])
            w.uint8(c["skin"]).uint8(c["face"]).uint8(c["hair_style"]).uint8(c["hair_color"])
            w.uint8(c["facial_hair"])
            w.uint8(0 if c["first_login"] and c["level"] == 1 else c["level"])
            w.uint32(c["zone"]).uint32(c["map"])
            w.float(c["x"]).float(c["y"]).float(c["z"])
            w.uint32(0)                             # guilde
            w.uint32(0)                             # flags (casque/cape caches, fantome...)
            w.uint8(1 if c["first_login"] else 0)   # premiere connexion -> cinematique
            w.uint32(0).uint32(0).uint32(0)         # familier : modele, niveau, famille
            for slot in range(EQUIPMENT_SLOTS):     # equipement visible : modele + type d'emplacement
                display, inv_type = self.server.items.enum_display(gear.get(c["guid"], {}).get(slot, 0))
                w.uint32(display).uint8(inv_type)
        await self.send(Opcode.SMSG_CHAR_ENUM, w.data())
        log.info("Liste des personnages envoyee a %s (%d)", self.account, len(chars))

    async def handle_char_create(self, p: PacketReader):
        end = p.data.index(b"\0", p.pos)
        raw_name = p.data[p.pos:end].decode("utf-8", "replace")
        p.pos = end + 1
        race, cls, gender, skin, face, hair_style, hair_color, facial_hair, _outfit = (p.uint8() for _ in range(9))

        async def reply(code: int):
            await self.send(Opcode.SMSG_CHAR_CREATE, bytes([code]))

        name, err = normalize_name(raw_name)
        if err:
            return await reply(err)
        if await self.server.chars.name_exists(name):
            return await reply(CHAR_CREATE_NAME_IN_USE)
        if await self.server.chars.count_for_account(self.account_id) >= MAX_CHARACTERS:
            return await reply(CHAR_CREATE_ACCOUNT_LIMIT)

        # Point de depart lu dans la base du monde de CMaNGOS (et la combinaison race/classe validee au passage)
        start = await self.server.world_db.query_one(
            "SELECT map, zone, position_x, position_y, position_z, orientation"
            " FROM playercreateinfo WHERE race = %s AND class = %s", (race, cls))
        if start is None:
            log.warning("Combinaison race %d / classe %d refusee", race, cls)
            return await reply(CHAR_CREATE_FAILED)

        guid = await self.server.chars.create({
            "account": self.account_id, "name": name, "race": race, "class": cls, "gender": gender,
            "skin": skin, "face": face, "hair_style": hair_style, "hair_color": hair_color,
            "facial_hair": facial_hair, "map": start["map"], "zone": start["zone"],
            "x": start["position_x"], "y": start["position_y"], "z": start["position_z"],
            "orientation": start["orientation"],
        })
        await self.give_outfit(guid, race, cls, gender)
        await self.server.update_realm_characters(self.account_id)
        await reply(CHAR_CREATE_SUCCESS)
        gd = self.server.gamedata
        log.info("Personnage cree : %s (%s %s, guid %d) pour %s", name, gd.race_name(race),
                 gd.class_name(cls), guid, self.account)

    async def handle_char_delete(self, p: PacketReader):
        guid = p.uint32() | (p.uint32() << 32)
        c = await self.server.chars.get(guid)
        if c is None or c["account"] != self.account_id:
            await self.send(Opcode.SMSG_CHAR_DELETE, bytes([CHAR_DELETE_FAILED]))
            return
        await self.server.chars.delete(guid)
        await self.server.update_realm_characters(self.account_id)
        await self.send(Opcode.SMSG_CHAR_DELETE, bytes([CHAR_DELETE_SUCCESS]))
        log.info("Personnage supprime : %s (guid %d) par %s", c["name"], guid, self.account)

    # ------------------------------------------------------------------ entree dans le monde
    async def handle_player_login(self, p: PacketReader):
        guid = p.uint32() | (p.uint32() << 32)
        c = await self.server.chars.get(guid)
        if c is None or c["account"] != self.account_id:
            await self.send(Opcode.SMSG_CHARACTER_LOGIN_FAILED, bytes([CHAR_LOGIN_NO_CHARACTER]))
            return
        gd = self.server.gamedata
        if not c["outfit_given"]:                       # personnage cree avant l'equipement de depart
            await self.give_outfit(guid, c["race"], c["class"], c["gender"])
        pl = Player(guid=guid, name=c["name"], race=c["race"], cls=c["class"], gender=c["gender"],
                    level=c["level"], map=c["map"], zone=c["zone"], x=c["x"], y=c["y"], z=c["z"],
                    o=c["orientation"], char=c)
        self.player = pl
        wdb = self.server.world_db
        if self.server.instances.is_instanced(pl.map):        # deconnecte dans un donjon : on retrouve sa copie
            pl.instance = await self.server.instances.login_instance(self, c["instance_id"])
        elif gd.map_type(pl.map) == gd.MAP_BATTLEGROUND:      # pas de retour dans un champ de bataille
            start = await wdb.query_one("SELECT map, position_x, position_y, position_z FROM playercreateinfo"
                                        " WHERE race = %s AND class = %s", (pl.race, pl.cls))
            if start:
                pl.map, pl.x, pl.y, pl.z = start["map"], start["position_x"], start["position_y"], start["position_z"]

        # 1. La carte et la position : le client lance l'ecran de chargement
        await self.send(Opcode.SMSG_LOGIN_VERIFY_WORLD,
                        PacketWriter().uint32(pl.map).float(pl.x).float(pl.y).float(pl.z).float(pl.o).data())
        # 2. Donnees de compte (macros, options...) : 8 empreintes MD5 vides
        await self.send(Opcode.SMSG_ACCOUNT_DATA_TIMES, bytes(8 * 16))
        await self.send(Opcode.SMSG_SET_REST_START, struct.pack("<I", 0))
        # 3. Point de retour de la pierre de foyer : le point de depart de la race (playercreateinfo)
        start = await self.server.world_db.query_one(
            "SELECT map, zone, position_x, position_y, position_z FROM playercreateinfo WHERE race = %s AND class = %s",
            (pl.race, pl.cls))
        self.bind = (start["map"], start["zone"], start["position_x"], start["position_y"], start["position_z"]) \
            if start else (pl.map, pl.zone, pl.x, pl.y, pl.z)
        bm, bz, bx, by, bzz = self.bind
        await self.send(Opcode.SMSG_BINDPOINTUPDATE,
                        PacketWriter().float(bx).float(by).float(bzz).uint32(bm).uint32(bz).data())
        await self.send(Opcode.SMSG_TUTORIAL_FLAGS, struct.pack("<8I", *([0xFFFFFFFF] * 8)))
        # 4. Sorts de depart (livre de sorts) et barre d'action (voir spells.py)
        # Sorts de depart + sorts appris chez les maitres (etape 16) ; les rangs remplaces ne sont pas envoyes
        await self.server.trainers.load()
        learned = await self.server.chars.spells(pl.guid)
        self.known_spells = set(await spells.initial_spells(self, pl.race, pl.cls)) | set(learned)
        self.proficiency = spells.proficiencies(gd, self.known_spells)     # (armes, armures)
        await spells.send_initial_spells(self, trainers.active_spells(self))
        await spells.send_action_buttons(self, c)
        # 5. Reputations (64 factions, toutes neutres pour l'instant)
        await self.send(Opcode.SMSG_INITIALIZE_FACTIONS, struct.pack("<I", 64) + bytes(64 * 5))
        # 6. Heure du monde et vitesse du temps
        await self.send(Opcode.SMSG_LOGIN_SETTIMESPEED,
                        struct.pack("<If", time_bit_fields(time.time()), 0.01666667))
        # 7. LE paquet : le joueur lui-meme, avec ses 1282 champs (seuls les non nuls sont envoyes)
        values = await build_player_values(pl, gd, wdb)
        values.set_uint32(F.PLAYER_FIELD_COINAGE, c["money"])
        values.set_uint32(F.PLAYER_XP, c["xp"])
        self.talent_reset_cost = c["talent_reset_cost"]
        values.set_uint32(F.PLAYER_CHARACTER_POINTS1, talents.free_points(self))      # points de talent libres
        self.dead = False
        # Les competences sont des champs du joueur, pas des paquets
        self.skills = await spells.initial_skills(self, pl.race, pl.cls, pl.level)
        self.skills += trainers.skills_from_spells(self, self.known_spells)  # ex. Epees apprises chez un maitre
        await mounts.apply_skill_effects(self, self.known_spells)            # ex. Monte apprise chez le maitre
        spells.apply_skills(values, self.skills)
        pl.values = values
        # Les objets : chacun est un objet du jeu ; le joueur ne garde que leurs guids et
        # le modele des objets equipes (que verront les autres joueurs)
        items = await self.server.chars.items(guid)
        mgr = self.server.items
        await mgr.load_templates(it["entry"] for it in items)
        self.inventory.items.clear()
        for it in items:
            if it["entry"] not in mgr.templates:
                continue
            self.inventory.items[it["slot"]] = InvItem(it["guid"], it["slot"], it["entry"], it["count"],
                                                       mgr.build_values(it["guid"], it["entry"], it["count"], guid))
        # Un objet dans un sac qui n'existe plus (ou trop petit) revient dans une case libre
        for pos, inv_item in sorted(self.inventory.items.items()):
            if pos >= 100 and not self.inventory.is_container_pos(pos):
                free = [p for p in self.inventory.free_slots(inv_item.entry) if p < 100]
                if free:
                    del self.inventory.items[pos]
                    inv_item.slot = free[0]
                    self.inventory.items[free[0]] = inv_item
                    await self.server.chars.move_items([(inv_item.low, free[0])])
        links = {}
        for pos, inv_item in sorted(self.inventory.items.items()):
            if pos >= 100 and not self.inventory.is_container_pos(pos):
                continue
            self.inventory.link(pos, inv_item, links)        # case du joueur ou du sac + ITEM_FIELD_CONTAINED
            if pos >= EQUIPMENT_END and mgr.templates[inv_item.entry]["InventoryType"] == INVTYPE_AMMO:
                values.set_uint32(F.PLAYER_AMMO_ID, inv_item.entry)
        # Le journal de quetes : lui aussi dans les champs du joueur
        await self.quests.load(values)
        await self.send_self_create()
        await self.send(Opcode.SMSG_INIT_WORLD_STATES, PacketWriter().uint32(pl.map).uint32(pl.zone).uint16(0).data())
        # Ce que le personnage a le droit d'equiper (sinon tout est rouge chez les marchands)
        await spells.send_proficiencies(self, *self.proficiency)

        # 8. Premiere connexion : la cinematique d'introduction de la race
        if c["first_login"]:
            await self.send(Opcode.SMSG_TRIGGER_CINEMATIC, struct.pack("<I", gd.race_cinematic(pl.race)))
            await self.server.chars.set_first_login_done(guid)
        log.info("\x1b[92m%s entre dans le monde\x1b[0m : %s %s niveau %d, carte %d (%.1f, %.1f, %.1f)",
                 pl.name, gd.race_name(pl.race), gd.class_name(pl.cls), pl.level, pl.map, pl.x, pl.y, pl.z)
        # 9. On rejoint le monde partage : les joueurs proches nous voient, et on les voit
        await self.server.world.add(self)
        await self.server.groups.on_login(self)                # on revient dans son groupe
        await self.server.guilds.on_login(self)                # message du jour, « X s'est connecte »
        await self.server.mail.on_login(self)                  # « Vous avez du courrier »
        await chat.system_message(self, "Bienvenue sur Ohana Python ! %d joueur(s) en ligne. Tape .aide"
                                  % len(self.server.world.online()))

    async def send_self_create(self):
        """Le joueur se « cree » lui-meme chez son client, avec tous ses objets : a la connexion, et apres
        chaque teleportation lointaine (le client oublie tout en changeant de carte).
        Ordre de CMaNGOS : objets equipes, le joueur, puis le reste (les sacs avant leur contenu)."""
        pl, mgr = self.player, self.server.items
        now = self.server.uptime_ms()
        equipped_blocks, other_blocks = [], []
        for pos, inv_item in sorted(self.inventory.items.items()):
            block = create_block(inv_item.guid, mgr.type_id(inv_item.entry), UPDATEFLAG_ALL, (0, 0, 0, 0), now,
                                 inv_item.values)
            (equipped_blocks if pos < EQUIPMENT_END else other_blocks).append(block)
        flags = UPDATEFLAG_SELF | UPDATEFLAG_ALL | UPDATEFLAG_LIVING | UPDATEFLAG_HAS_POSITION
        player_block = create_block(pl.guid, TYPEID_PLAYER, flags, (pl.x, pl.y, pl.z, pl.o), now, pl.values)
        for packet in update_packets(equipped_blocks + [player_block] + other_blocks):
            await self.send(Opcode.SMSG_UPDATE_OBJECT, packet)

    async def teleport_far(self, map_id: int, x: float, y: float, z: float, o: float, instance: int = 0):
        """Teleportation vers une autre carte (ou une autre copie de donjon) : ecran de chargement.
        SMSG_TRANSFER_PENDING (carte) puis SMSG_NEW_WORLD (carte, x, y, z, o) ; on quitte le monde tout de suite,
        on y revient quand le client repond MSG_MOVE_WORLDPORT_ACK (carte chargee)."""
        pl = self.player
        await casting.interrupt(self)
        await trade.cancel(self)
        if self.looting:
            await loot.release(self, self.looting)
        self.attacking = 0
        self.gossip = self.vendor = None
        await self.server.world.remove(self)
        log.info("%s part vers %s (carte %d, instance %d)", pl.name, self.server.gamedata.map_name(map_id),
                 map_id, instance)
        pl.map, pl.x, pl.y, pl.z, pl.o, pl.instance = map_id, x, y, z, o, instance
        self.transfer = map_id
        await self.send(Opcode.SMSG_TRANSFER_PENDING, struct.pack("<I", map_id))
        await self.send(Opcode.SMSG_NEW_WORLD, struct.pack("<Iffff", map_id, x, y, z, o))

    async def handle_worldport_ack(self, p: PacketReader):
        """La nouvelle carte est chargee : on renvoie le joueur a lui-meme, puis on rejoint le monde."""
        if self.player is None or self.transfer is None:
            return
        self.transfer = None
        pl = self.player
        await self.send_self_create()
        # Les etats du monde : le score d'un champ de bataille (etape 30), sinon rien
        states = self.server.battlegrounds.init_world_states(self)
        w = PacketWriter().uint32(pl.map).uint32(3277 if states else pl.zone).uint16(len(states))
        for field_id, value in states:
            w.uint32(field_id).uint32(value)
        await self.send(Opcode.SMSG_INIT_WORLD_STATES, w.data())
        self._last_vis_check = (time.monotonic(), (pl.x, pl.y))
        await self.server.world.add(self)
        await self.server.battlegrounds.on_arrive(self)
        await self.save_player()
        log.info("%s arrive sur %s (%.1f, %.1f, %.1f)", pl.name, self.server.gamedata.map_name(pl.map), pl.x, pl.y, pl.z)

    async def handle_name_query(self, p: PacketReader):
        """Le client demande le nom d'un joueur a partir de son guid (pour l'afficher au-dessus de sa tete)."""
        guid = p.uint32() | (p.uint32() << 32)
        c = await self.server.chars.get(guid)
        if c is None:
            return
        w = PacketWriter().uint64(guid).cstring(c["name"]).uint8(0)   # 0 = meme royaume
        w.uint32(c["race"]).uint32(c["gender"]).uint32(c["class"])
        await self.send(Opcode.SMSG_NAME_QUERY_RESPONSE, w.data())

    async def handle_query_time(self, p: PacketReader):
        await self.send(Opcode.SMSG_QUERY_TIME_RESPONSE, struct.pack("<I", int(time.time())))

    async def handle_zone_update(self, p: PacketReader):
        if self.player:
            self.player.zone = p.uint32()

    async def handle_movement(self, p: PacketReader):
        """MSG_MOVE_* : drapeaux, temps, x, y, z, orientation...
        On met a jour la position, puis on RELAIE le paquet tel quel aux joueurs qui nous voient,
        precede de notre guid compacte (c'est exactement ce que fait mangosd)."""
        if not self.player or p.remaining() < 24 or self.transfer is not None:
            return
        pl = self.player
        pl.move_flags = p.uint32()                   # avance, recule, saute, nage...
        p.uint32()                                   # horodatage du client
        old = (pl.x, pl.y)
        pl.x, pl.y, pl.z, pl.o = p.float(), p.float(), p.float(), p.float()
        await self.server.world.send_to_viewers(self, self.opcode, pack_guid(pl.guid) + p.data)
        await mounts.on_movement(self)                       # entrer dans l'eau : on descend de monture
        if abs(pl.x - old[0]) + abs(pl.y - old[1]) > 0.1:   # bouger = se lever
            await self.server.auras.interrupt(pl.guid, casting.AURA_INTERRUPT_NOT_SEATED)
        # Visibilite recalculee au plus toutes les secondes, ou si on a bouge de plus de 10 metres
        now = time.monotonic()
        last_t, last_pos = self._last_vis_check
        if last_pos is None or now - last_t > 1.0 or abs(pl.x - last_pos[0]) + abs(pl.y - last_pos[1]) > 10:
            self._last_vis_check = (now, (pl.x, pl.y))
            await self.server.world.update_visibility(self)

    async def teleport_near(self, x: float, y: float, z: float, o: float):
        """Teleportation sur la meme carte : MSG_MOVE_TELEPORT_ACK (guid, compteur, infos de mouvement).
        Le client se deplace et repond MSG_MOVE_TELEPORT_ACK ; les autres voient un saut de position."""
        pl = self.player
        self._teleport_counter = getattr(self, "_teleport_counter", 0) + 1
        move = struct.pack("<IIffffI", 0, self.server.uptime_ms(), x, y, z, o, 0)
        await self.send(Opcode.MSG_MOVE_TELEPORT_ACK, pack_guid(pl.guid) + struct.pack("<I", self._teleport_counter) + move)
        pl.x, pl.y, pl.z, pl.o = x, y, z, o
        await self.server.world.send_to_viewers(self, Opcode.MSG_MOVE_HEARTBEAT, pack_guid(pl.guid) + move)
        self._last_vis_check = (time.monotonic(), (x, y))
        await self.server.world.update_visibility(self)
        log.info("%s est teleporte(e) en (%.1f, %.1f, %.1f)", pl.name, x, y, z)

    async def handle_standstate(self, p: PacketReader):
        """/assis, /debout, /dormir : notre premiere mise a jour de VALEURS.
        Un seul champ change (octet 0 de UNIT_FIELD_BYTES_1) : on n'envoie que lui."""
        if not self.player:
            return
        state = p.uint8()
        pl = self.player
        if state == 0:                               # debout : on arrete de manger / boire
            await self.server.auras.interrupt(pl.guid, casting.AURA_INTERRUPT_NOT_SEATED)
        pl.values.set_byte(UNIT_FIELD_BYTES_1, 0, state)
        await self.send(Opcode.SMSG_STANDSTATE_UPDATE, bytes([state]))
        await self.server.world.send_to_viewers(self, Opcode.SMSG_UPDATE_OBJECT,
                                                values_update_packet(pl.guid, pl.values, [UNIT_FIELD_BYTES_1]),
                                                include_self=True)

    async def give_outfit(self, guid: int, race: int, cls: int, gender: int):
        """Equipement de depart : CharStartOutfit.dbc (+ playercreateinfo_item), equipe si possible,
        sinon range dans le sac a dos."""
        mgr = self.server.items
        placed = mgr.place(await mgr.starting_items(race, cls, gender))
        await self.server.chars.give_items(guid, placed)
        log.info("Equipement de depart donne au personnage %d : %d objet(s)", guid, len(placed))

    async def handle_item_query(self, p: PacketReader):
        """Fiche d'un objet (nom, icone, statistiques...), gardee ensuite dans WDB/itemcache.wdb."""
        entry = p.uint32()
        await self.server.items.load_templates([entry])
        await self.send(Opcode.SMSG_ITEM_QUERY_SINGLE_RESPONSE,
                        self.server.items.query_response(entry, LOCALE_INDEX.get(self.locale)))

    async def handle_creature_query(self, p: PacketReader):
        """Le client demande le nom, le titre et le type d'une creature (il les garde ensuite dans son
        cache WDB/creaturecache.wdb). Le nom est envoye dans la langue du compte."""
        entry = p.uint32()
        mgr = self.server.world.creatures
        await mgr.load_templates({entry})
        names = mgr.localized_names(entry, self.locale)
        if names is None:
            await self.send(Opcode.SMSG_CREATURE_QUERY_RESPONSE, struct.pack("<I", entry | 0x80000000))
            return
        t = mgr.templates[entry]
        w = PacketWriter().uint32(entry).cstring(names[0]).uint8(0).uint8(0).uint8(0).cstring(names[1])
        w.uint32(t["CreatureTypeFlags"]).uint32(t["CreatureType"]).uint32(t["Family"]).uint32(t["Rank"])
        w.uint32(0).uint32(t["PetSpellDataId"]).uint32(t["DisplayId1"]).uint16(t["Civilian"])
        await self.send(Opcode.SMSG_CREATURE_QUERY_RESPONSE, w.data())

    def log_chat(self, msg_type: int, text: str):
        kind = {0: "dit", 1: "groupe", 2: "raid", 3: "guilde", 0x58: "avertissement", 4: "officier", 5: "crie", 6: "chuchote", 8: "emote"}.get(msg_type, "?")
        log.info("[%s] %s %s : %s", "chat", self.player.name, kind, text)

    async def handle_logout_request(self, p: PacketReader):
        # uint32 0 = deconnexion autorisee, uint8 1 = immediate (pas d'attente de 20 secondes)
        await self.send(Opcode.SMSG_LOGOUT_RESPONSE, struct.pack("<IB", 0, 1))
        await trade.cancel(self, trade.TRADE_STATUS_TARGET_LOGOUT, sendback=False)
        await self.server.battlegrounds.on_logout(self)
        await self.save_player()
        self.server.auras.by_unit.pop(self.player.guid, None)
        self.casting = None
        await self.server.world.remove(self)
        await self.server.groups.on_logout(self)
        await self.server.guilds.on_logout(self)
        log.info("%s quitte le monde", self.player.name)
        self.player = None
        await self.send(Opcode.SMSG_LOGOUT_COMPLETE)

    async def save_player(self):
        pl = self.player
        await self.server.chars.save_position(pl.guid, pl.map, pl.zone, pl.x, pl.y, pl.z, pl.o, pl.instance)
