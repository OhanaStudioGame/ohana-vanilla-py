"""
Discussion : /dire, /crier, /e, /chuchoter, et les commandes qui commencent par un point.

CMSG_MESSAGECHAT (client -> serveur) : uint32 type, uint32 langue, puis
    dire / crier / emote : le message
    chuchoter            : le destinataire, puis le message

SMSG_MESSAGECHAT (serveur -> client) : uint8 type, uint32 langue, puis un en-tete qui
depend du type (le guid de l'auteur, deux fois pour dire/crier), puis
uint32 longueur + message + uint8 "tag" (AFK, NPD, MJ...).

La langue compte : un Orc qui /dit quelque chose en orcien apparait en charabia pour
un Humain. C'est le client qui brouille le texte, le serveur se contente de transmettre.
"""
from __future__ import annotations

from typing import TYPE_CHECKING

from ..shared.bytebuf import PacketReader, PacketWriter
from .creatures import LOCALE_INDEX
from .opcodes import Opcode

if TYPE_CHECKING:
    from .session import WorldSession

CHAT_MSG_SAY = 0x00
CHAT_MSG_PARTY = 0x01
CHAT_MSG_YELL = 0x05
CHAT_MSG_WHISPER = 0x06
CHAT_MSG_WHISPER_INFORM = 0x07
CHAT_MSG_EMOTE = 0x08
CHAT_MSG_SYSTEM = 0x0A
LANG_UNIVERSAL = 0

SAY_RANGE = 25.0      # metres (comme CMaNGOS : ListenRange.Say)
YELL_RANGE = 300.0


def chat_packet(msg_type: int, lang: int, guid: int, text: str) -> bytes:
    w = PacketWriter().uint8(msg_type).uint32(lang)
    w.uint64(guid)
    if msg_type in (CHAT_MSG_SAY, CHAT_MSG_YELL):
        w.uint64(guid)                               # oui, deux fois
    body = text.encode("utf-8")
    w.uint32(len(body) + 1).bytes(body + b"\0")
    w.uint8(0)                                       # tag
    return w.data()


def read_cstring(p: PacketReader) -> str:
    end = p.data.index(b"\0", p.pos)
    s = p.data[p.pos:end].decode("utf-8", "replace")
    p.pos = end + 1
    return s


async def system_message(s: "WorldSession", text: str):
    for line in text.split("\n"):
        await s.send(Opcode.SMSG_MESSAGECHAT, chat_packet(CHAT_MSG_SYSTEM, LANG_UNIVERSAL, 0, line))


async def handle_messagechat(s: "WorldSession", p: PacketReader):
    msg_type, lang = p.uint32(), p.uint32()
    world, me = s.server.world, s.player
    if me is None:
        return

    if msg_type in (CHAT_MSG_SAY, CHAT_MSG_YELL, CHAT_MSG_EMOTE):
        text = read_cstring(p)
        if not text:
            return
        if text.startswith(".") and await handle_command(s, text[1:]):
            return
        if msg_type == CHAT_MSG_EMOTE:
            packet = chat_packet(CHAT_MSG_EMOTE, LANG_UNIVERSAL, me.guid, text)
            await world.send_in_range(s, SAY_RANGE, Opcode.SMSG_MESSAGECHAT, packet)
        else:
            packet = chat_packet(msg_type, lang, me.guid, text)
            await world.send_in_range(s, SAY_RANGE if msg_type == CHAT_MSG_SAY else YELL_RANGE,
                                      Opcode.SMSG_MESSAGECHAT, packet)
        s.log_chat(msg_type, text)

    elif msg_type in (0x02, 0x58):                       # /raid et /avertissement de raid (etape 24)
        text = read_cstring(p)
        if not text:
            return
        if text.startswith(".") and await handle_command(s, text[1:]):
            return
        await s.server.groups.raid_chat(s, msg_type, lang, text)
        s.log_chat(msg_type, text)

    elif msg_type in (0x03, 0x04):                       # /guilde et /officier (etape 23)
        text = read_cstring(p)
        if not text:
            return
        if text.startswith(".") and await handle_command(s, text[1:]):
            return
        await s.server.guilds.chat(s, msg_type == 0x04, lang, text)
        s.log_chat(msg_type, text)

    elif msg_type == CHAT_MSG_PARTY:                     # /g ou /groupe
        text = read_cstring(p)
        if not text:
            return
        if text.startswith(".") and await handle_command(s, text[1:]):
            return
        await s.server.groups.party_chat(s, lang, text)
        s.log_chat(msg_type, text)

    elif msg_type == CHAT_MSG_WHISPER:
        target_name, text = read_cstring(p), read_cstring(p)
        target = world.find_by_name(target_name)
        if target is None:
            await system_message(s, "%s n'est pas connecte." % target_name.capitalize())
            return
        await target.send(Opcode.SMSG_MESSAGECHAT, chat_packet(CHAT_MSG_WHISPER, lang, me.guid, text))
        # "A Aurora : ..." chez l'expediteur (le guid est celui du destinataire)
        await s.send(Opcode.SMSG_MESSAGECHAT, chat_packet(CHAT_MSG_WHISPER_INFORM, lang, target.player.guid, text))
        s.log_chat(msg_type, "-> %s : %s" % (target.player.name, text))


# ---------------------------------------------------------------------- commandes
async def handle_command(s: "WorldSession", line: str) -> bool:
    parts = line.split()
    if not parts:
        return False
    cmd = parts[0].lower()
    me = s.player
    gd = s.server.gamedata

    if cmd in ("aide", "help"):
        await system_message(s, "Commandes : .aide  .gps  .qui  .argent <pieces d'or>  .competences  .niveau <n>  .objet <id> [nombre]"
                                "  .tp <carte> <x> <y> <z>  .donjon [nom]  .instance")
    elif cmd in ("argent", "money"):
        from .gossip import command_money          # import ici pour eviter un import circulaire
        await command_money(s, parts[1:])
    elif cmd in ("niveau", "level"):
        from .combat import command_level
        await command_level(s, parts[1:])
    elif cmd in ("objet", "additem"):
        await command_item(s, parts[1:])
    elif cmd in ("competences", "skills"):
        from .spells import command_skills
        await command_skills(s)
    elif cmd == "gps":
        await system_message(s, "Carte %d, zone %d : X %.2f  Y %.2f  Z %.2f  orientation %.2f"
                             % (me.map, me.zone, me.x, me.y, me.z, me.o)
                             + ("  (instance %d)" % me.instance if me.instance else ""))
    elif cmd in ("tp", "teleport"):
        await command_teleport(s, parts[1:])
    elif cmd in ("donjon", "dungeon"):
        await command_dungeon(s, " ".join(parts[1:]))
    elif cmd == "instance":
        await command_instance(s)
    elif cmd in ("qui", "who"):
        lines = ["%d joueur(s) en ligne :" % len(s.server.world.online())]
        for other in s.server.world.online():
            p = other.player
            lines.append("  %s - %s %s niveau %d (carte %d)" % (p.name, gd.race_name(p.race),
                                                                gd.class_name(p.cls), p.level, p.map))
        await system_message(s, "\n".join(lines))
    else:
        await system_message(s, "Commande inconnue : .%s (tape .aide)" % cmd)
    return True


async def command_teleport(s: "WorldSession", args: list[str]):
    """.tp <carte> <x> <y> <z> [orientation] : teleportation n'importe ou (une autre carte = ecran de chargement)."""
    try:
        map_id, x, y, z = int(args[0]), float(args[1]), float(args[2]), float(args[3])
        o = float(args[4]) if len(args) > 4 else s.player.o
    except (IndexError, ValueError):
        await system_message(s, "Usage : .tp <carte> <x> <y> <z> [orientation]   (.gps donne la position actuelle)")
        return
    if s.server.gamedata.map_type(map_id) < 0:
        await system_message(s, "Carte %d inconnue (Map.dbc)" % map_id)
        return
    await s.server.instances.teleport(s, map_id, x, y, z, o)


async def command_dungeon(s: "WorldSession", name: str):
    """.donjon <nom> : a l'entree d'un donjon (declencheurs de areatrigger_teleport qui menent a un donjon).
    Les conditions (niveau, objet, quete) s'appliquent comme en passant la porte, sauf pour un MJ."""
    inst, gd = s.server.instances, s.server.gamedata
    idx = LOCALE_INDEX.get(s.locale)
    entrances = {}
    for row in inst.triggers.values():
        m = row["target_map"]
        if inst.is_instanced(m) and m not in entrances:
            entrances[m] = row
    if not name:
        names = sorted(gd.map_name(m, idx) for m in entrances)
        await system_message(s, "%d donjons : %s" % (len(names), ", ".join(names) or "aucun (table areatrigger_teleport vide)"))
        return
    wanted = name.lower()
    found = [r for m, r in entrances.items()
             if wanted in gd.map_name(m, idx).lower() or wanted in (r["name"] or "").lower()]
    if not found:
        await system_message(s, "Aucun donjon ne correspond a « %s » (tape .donjon pour la liste)" % name)
        return
    await inst.use_teleport(s, found[0])


async def command_instance(s: "WorldSession"):
    me = s.player
    inst = s.server.instances.instances.get(me.instance)
    if inst is None:
        await system_message(s, "Vous n'etes pas dans une instance.")
        return
    owner = ("groupe de %s" % inst.owner.leader_name) if not isinstance(inst.owner, int) else "un joueur seul"
    await system_message(s, "Instance %d de %s : %d joueur(s), %d creature(s) en vie, liee a : %s"
                         % (inst.id, s.server.gamedata.map_name(inst.map, LOCALE_INDEX.get(s.locale)),
                            len(inst.players), sum(1 for c in inst.creatures if not c.dead), owner))


async def command_item(s: "WorldSession", args: list[str]):
    """.objet <id> [nombre] : cree un objet dans les sacs (pour tester une bride, une arme...)."""
    try:
        entry, count = int(args[0]), int(args[1]) if len(args) > 1 else 1
    except (IndexError, ValueError):
        await system_message(s, "Usage : .objet <id> [nombre]")
        return
    items, inv = s.server.items, s.inventory
    await items.load_templates([entry])
    if entry not in items.templates:
        await system_message(s, "Objet %d introuvable" % entry)
        return
    count = max(1, min(count, 1000))
    if not inv.can_store(entry, count):
        await system_message(s, "Pas assez de place dans les sacs")
        return
    it = await inv.add(entry, count)
    if it:
        await inv.push_result(it, count, from_npc=False)
    await s.quests.on_items_changed(entry, count)
