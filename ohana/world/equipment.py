"""
Gerer son inventaire (etape 9) : equiper, deplacer, empiler, separer, detruire.

LES PAQUETS DU CLIENT (le sac a dos et l'equipement sont dans le « sac » 255, le joueur lui-meme)
  CMSG_SWAP_INV_ITEM      emplacement source, emplacement cible  (glisser-deposer sans sac)
  CMSG_SWAP_ITEM          sac cible, emplacement cible, sac source, emplacement source
  CMSG_AUTOEQUIP_ITEM     sac, emplacement                       (clic droit sur un objet du sac)
  CMSG_AUTOSTORE_BAG_ITEM sac source, emplacement source, sac cible   (deposer sur l'icone du sac)
  CMSG_SPLIT_ITEM         sac source, emplacement, sac cible, emplacement, quantite  (Maj + clic)
  CMSG_DESTROYITEM        sac, emplacement, quantite, 3 octets inutilises  (la poubelle)

Le serveur verifie TOUT, puis renvoie le nouvel etat avec SMSG_UPDATE_OBJECT (les guids ranges dans
PLAYER_FIELD_INV_SLOT_*, la tenue visible PLAYER_VISIBLE_ITEM_*). S'il refuse, il envoie
SMSG_INVENTORY_CHANGE_FAILURE avec un code d'erreur : le client affiche le message en rouge
(« Vous ne pouvez pas utiliser cet objet », « Niveau 10 requis »...) et remet l'objet a sa place.

Pas encore gere : les sacs (emplacements 19-22 et leur contenu), les munitions, la banque.
"""
from __future__ import annotations

import logging
import struct
from typing import TYPE_CHECKING

from ..shared.bytebuf import PacketReader
from . import update_fields as F
from .inventory import InvItem
from .items import (BACKPACK_END, BACKPACK_START, EQUIPMENT_END, ITEM_FLAG_BOUND, SLOTS_BY_INVENTORY_TYPE)
from .opcodes import Opcode
from .update import UPDATEFLAG_ALL, create_block, update_packets, values_update_packet
from .update_fields import TYPEID_ITEM

if TYPE_CHECKING:
    from .session import WorldSession

log = logging.getLogger("world")

INVENTORY_SLOT_BAG_0 = 255                 # « le sac » qui contient l'equipement et le sac a dos
SLOT_MAINHAND, SLOT_OFFHAND = 15, 16
BAG_SLOTS = range(19, 23)

INVTYPE_WEAPON, INVTYPE_SHIELD, INVTYPE_2HWEAPON = 13, 14, 17
INVTYPE_WEAPONOFFHAND = 22
ITEM_CLASS_WEAPON, ITEM_CLASS_ARMOR = 2, 4
BIND_WHEN_EQUIPPED = 2
SPELL_DUAL_WIELD = 674                     # « Ambidextrie » : arme a une main dans la main gauche

# Codes d'erreur (InventoryResult) : c'est le CLIENT qui a les textes, en francais
EQUIP_ERR_CANT_EQUIP_LEVEL_I = 1           # « Il faut etre de niveau %d pour utiliser cet objet. »
EQUIP_ERR_CANT_EQUIP_SKILL = 2             # « Vous n'avez pas la competence requise. »
EQUIP_ERR_ITEM_DOESNT_GO_TO_SLOT = 3       # « Cet objet ne va pas a cet emplacement. »
EQUIP_ERR_NO_REQUIRED_PROFICIENCY = 8      # « Vous ne savez pas utiliser ce type d'objet. »
EQUIP_ERR_YOU_CAN_NEVER_USE_THAT_ITEM = 10
EQUIP_ERR_CANT_EQUIP_WITH_TWOHANDED = 13   # « Impossible avec une arme a deux mains equipee. »
EQUIP_ERR_CANT_DUAL_WIELD = 14             # « Vous ne savez pas manier deux armes. »
EQUIP_ERR_ITEM_CANT_BE_EQUIPPED = 20
EQUIP_ERR_ITEMS_CANT_BE_SWAPPED = 21
EQUIP_ERR_ITEM_NOT_FOUND = 23
EQUIP_ERR_TRIED_TO_SPLIT_MORE_THAN_COUNT = 26
EQUIP_ERR_COULDNT_SPLIT_ITEMS = 27
EQUIP_ERR_INVENTORY_FULL = 50


async def send_error(s: "WorldSession", code: int, it: InvItem | None = None, it2: InvItem | None = None,
                     required_level: int = 0):
    data = struct.pack("<B", code)
    if code == EQUIP_ERR_CANT_EQUIP_LEVEL_I:
        data += struct.pack("<I", required_level)
    data += struct.pack("<QQB", it.guid if it else 0, it2.guid if it2 else 0, 0)
    await s.send(Opcode.SMSG_INVENTORY_CHANGE_FAILURE, data)


def template(s: "WorldSession", it: InvItem) -> dict:
    return s.server.items.templates[it.entry]


def valid_slot(slot: int) -> bool:
    return 0 <= slot < EQUIPMENT_END or BACKPACK_START <= slot < BACKPACK_END


def skill_value(s: "WorldSession", skill_id: int) -> int:
    return next((value for sid, _step, value, _max in s.skills if sid == skill_id), 0)


def check_equip(s: "WorldSession", t: dict, slot: int) -> int:
    """0 si l'objet `t` peut aller a l'emplacement d'equipement `slot`, sinon le code d'erreur."""
    pl = s.player
    inv_type = t["InventoryType"]
    if inv_type not in SLOTS_BY_INVENTORY_TYPE:
        return EQUIP_ERR_ITEM_CANT_BE_EQUIPPED
    if slot not in SLOTS_BY_INVENTORY_TYPE[inv_type]:
        return EQUIP_ERR_ITEM_DOESNT_GO_TO_SLOT
    # Classes et races autorisees (-1 ou 0 = toutes)
    allowed_class, allowed_race = t["AllowableClass"], t["AllowableRace"]
    if allowed_class > 0 and not allowed_class & (1 << (pl.cls - 1)):
        return EQUIP_ERR_YOU_CAN_NEVER_USE_THAT_ITEM
    if allowed_race > 0 and not allowed_race & (1 << (pl.race - 1)):
        return EQUIP_ERR_YOU_CAN_NEVER_USE_THAT_ITEM
    if t["RequiredLevel"] > pl.level:
        return EQUIP_ERR_CANT_EQUIP_LEVEL_I
    # Maitrises (etape 8) : dagues, cuir, tissu...
    weapon_mask, armor_mask = s.proficiency
    subclass_bit = 1 << t["subclass"]
    if t["class"] == ITEM_CLASS_WEAPON and not weapon_mask & subclass_bit:
        return EQUIP_ERR_NO_REQUIRED_PROFICIENCY
    if t["class"] == ITEM_CLASS_ARMOR and not armor_mask & subclass_bit:
        return EQUIP_ERR_NO_REQUIRED_PROFICIENCY
    if t["RequiredSkill"] and skill_value(s, t["RequiredSkill"]) < t["RequiredSkillRank"]:
        return EQUIP_ERR_CANT_EQUIP_SKILL
    # Une arme dans la main gauche : il faut savoir manier deux armes
    if slot == SLOT_OFFHAND and inv_type in (INVTYPE_WEAPON, INVTYPE_WEAPONOFFHAND) \
            and SPELL_DUAL_WIELD not in s.known_spells:
        return EQUIP_ERR_CANT_DUAL_WIELD
    return 0


# ---------------------------------------------------------------------- appliquer des deplacements
async def apply_moves(s: "WorldSession", moves: list[tuple[InvItem, int]]):
    """Deplace des objets (echanges compris), enregistre, et previent le client et ceux qui nous voient."""
    inv, pl = s.inventory, s.player
    changed = set()
    for it, new_slot in moves:
        if inv.items.get(it.slot) is it:
            del inv.items[it.slot]
        changed |= {it.slot, new_slot}
    for it, new_slot in moves:
        it.slot = new_slot
        inv.items[new_slot] = it
    await s.server.chars.move_items([(it.low, new_slot) for it, new_slot in moves])

    fields, visible = [], []
    for slot in sorted(changed):
        it = inv.items.get(slot)
        base = F.PLAYER_FIELD_INV_SLOT_HEAD + 2 * slot
        pl.values.set_uint64(base, it.guid if it else 0)
        fields += [base, base + 1]
        if slot < EQUIPMENT_END:
            field = F.PLAYER_VISIBLE_ITEM_1_0 + F.VISIBLE_ITEM_STRIDE * slot
            pl.values.set_uint32(field, it.entry if it else 0)
            fields.append(field)
            visible.append(field)
            if it and template(s, it)["bonding"] == BIND_WHEN_EQUIPPED \
                    and not it.values.get(F.ITEM_FIELD_FLAGS) & ITEM_FLAG_BOUND:
                # « Lie quand equipe » : desormais lie au personnage
                it.values.set_uint32(F.ITEM_FIELD_FLAGS, it.values.get(F.ITEM_FIELD_FLAGS) | ITEM_FLAG_BOUND)
                await s.send(Opcode.SMSG_UPDATE_OBJECT, values_update_packet(it.guid, it.values, [F.ITEM_FIELD_FLAGS]))
    await s.send(Opcode.SMSG_UPDATE_OBJECT, values_update_packet(pl.guid, pl.values, fields))
    if visible:       # les autres joueurs voient notre nouvelle tenue
        await s.server.world.send_to_viewers(s, Opcode.SMSG_UPDATE_OBJECT,
                                             values_update_packet(pl.guid, pl.values, visible))


async def set_count(s: "WorldSession", it: InvItem, count: int):
    it.count = count
    it.values.set_uint32(F.ITEM_FIELD_STACK_COUNT, count)
    await s.server.chars.set_item_count(it.low, count)
    await s.send(Opcode.SMSG_UPDATE_OBJECT, values_update_packet(it.guid, it.values, [F.ITEM_FIELD_STACK_COUNT]))


# ---------------------------------------------------------------------- deplacer / echanger
async def move(s: "WorldSession", src: int, dst: int):
    inv = s.inventory
    it = inv.items.get(src)
    if it is None:
        await send_error(s, EQUIP_ERR_ITEM_NOT_FOUND)
        return
    if src == dst:
        return
    other = inv.items.get(dst)
    if not valid_slot(src) or not valid_slot(dst):     # sacs (19-22) : pas encore
        await send_error(s, EQUIP_ERR_ITEMS_CANT_BE_SWAPPED, it, other)
        return
    t = template(s, it)

    # 1. Meme objet empilable dans le sac a dos : on complete la pile cible
    stack = max(1, t["stackable"])
    if other and other.entry == it.entry and stack > 1 and src >= BACKPACK_START and dst >= BACKPACK_START \
            and other.count < stack:
        n = min(stack - other.count, it.count)
        await set_count(s, other, other.count + n)
        if n == it.count:
            await inv.remove(it)
        else:
            await set_count(s, it, it.count - n)
        log.info("%s empile %d x %d", s.player.name, n, it.entry)
        return

    # 2. Les regles d'equipement, dans les deux sens de l'echange
    if dst < EQUIPMENT_END:
        err = check_equip(s, t, dst)
        if err:
            await send_error(s, err, it, other, t["RequiredLevel"])
            return
    if other and src < EQUIPMENT_END:
        ot = template(s, other)
        err = check_equip(s, ot, src)
        if err:
            await send_error(s, err, other, it, ot["RequiredLevel"])
            return

    moves = [(it, dst)] + ([(other, src)] if other else [])

    # 3. Armes a deux mains : la main gauche doit etre libre
    mainhand = inv.items.get(SLOT_MAINHAND)
    if dst == SLOT_OFFHAND and mainhand and mainhand is not it \
            and template(s, mainhand)["InventoryType"] == INVTYPE_2HWEAPON:
        await send_error(s, EQUIP_ERR_CANT_EQUIP_WITH_TWOHANDED, it, other)
        return
    offhand = inv.items.get(SLOT_OFFHAND)
    if dst == SLOT_MAINHAND and t["InventoryType"] == INVTYPE_2HWEAPON and offhand and offhand is not it:
        # Comme dans le vrai jeu : l'objet de la main gauche retourne dans le sac
        free = [x for x in inv.free_slots()] + ([src] if src >= BACKPACK_START and not other else [])
        if not free:
            await send_error(s, EQUIP_ERR_INVENTORY_FULL, it, offhand)
            return
        moves.append((offhand, min(free)))

    await apply_moves(s, moves)
    log.info("%s deplace %d : %d -> %d%s", s.player.name, it.entry, src, dst,
             " (echange avec %d)" % other.entry if other else "")


def read_bag_slot(p: PacketReader) -> tuple[int, int]:
    return p.uint8(), p.uint8()


async def handle_swap_inv_item(s: "WorldSession", p: PacketReader):
    src, dst = p.uint8(), p.uint8()
    await move(s, src, dst)


async def handle_swap_item(s: "WorldSession", p: PacketReader):
    dst_bag, dst = read_bag_slot(p)
    src_bag, src = read_bag_slot(p)
    if dst_bag != INVENTORY_SLOT_BAG_0 or src_bag != INVENTORY_SLOT_BAG_0:
        await send_error(s, EQUIP_ERR_ITEMS_CANT_BE_SWAPPED, s.inventory.items.get(src) if src_bag == 255 else None)
        return
    await move(s, src, dst)


async def handle_autoequip_item(s: "WorldSession", p: PacketReader):
    """Clic droit sur un objet du sac : on choisit le bon emplacement."""
    bag, src = read_bag_slot(p)
    it = s.inventory.items.get(src) if bag == INVENTORY_SLOT_BAG_0 else None
    if it is None:
        await send_error(s, EQUIP_ERR_ITEM_NOT_FOUND)
        return
    t = template(s, it)
    options = SLOTS_BY_INVENTORY_TYPE.get(t["InventoryType"], [])
    options = [o for o in options if o < EQUIPMENT_END]          # pas les sacs
    if not options:
        await send_error(s, EQUIP_ERR_ITEM_CANT_BE_EQUIPPED, it)
        return
    items = s.inventory.items
    if t["InventoryType"] == INVTYPE_WEAPON:
        # Arme a une main : main droite si libre, sinon main gauche si on sait manier deux armes
        if SLOT_MAINHAND not in items:
            slot = SLOT_MAINHAND
        elif SPELL_DUAL_WIELD in s.known_spells and SLOT_OFFHAND not in items:
            slot = SLOT_OFFHAND
        else:
            slot = SLOT_MAINHAND
    else:
        slot = next((o for o in options if o not in items), options[0])
    await move(s, src, slot)


async def handle_autostore_bag_item(s: "WorldSession", p: PacketReader):
    """Objet depose sur l'icone du sac a dos : premiere case libre."""
    src_bag, src = read_bag_slot(p)
    dst_bag = p.uint8()
    it = s.inventory.items.get(src) if src_bag == INVENTORY_SLOT_BAG_0 else None
    if it is None or dst_bag != INVENTORY_SLOT_BAG_0:
        await send_error(s, EQUIP_ERR_ITEMS_CANT_BE_SWAPPED, it)
        return
    if src >= BACKPACK_START:
        return                                         # deja dans le sac a dos
    free = s.inventory.free_slots()
    if not free:
        await send_error(s, EQUIP_ERR_INVENTORY_FULL, it)
        return
    await move(s, src, free[0])


# ---------------------------------------------------------------------- separer une pile
async def handle_split_item(s: "WorldSession", p: PacketReader):
    src_bag, src = read_bag_slot(p)
    dst_bag, dst = read_bag_slot(p)
    count = p.uint8()
    inv, pl = s.inventory, s.player
    it = inv.items.get(src) if src_bag == INVENTORY_SLOT_BAG_0 else None
    if it is None:
        await send_error(s, EQUIP_ERR_ITEM_NOT_FOUND)
        return
    if dst_bag != INVENTORY_SLOT_BAG_0 or not BACKPACK_START <= dst < BACKPACK_END or src == dst:
        await send_error(s, EQUIP_ERR_COULDNT_SPLIT_ITEMS, it)
        return
    if count == 0 or count >= it.count:
        await send_error(s, EQUIP_ERR_TRIED_TO_SPLIT_MORE_THAN_COUNT, it)
        return
    other = inv.items.get(dst)
    if other:
        stack = max(1, template(s, it)["stackable"])
        if other.entry != it.entry or other.count + count > stack:
            await send_error(s, EQUIP_ERR_COULDNT_SPLIT_ITEMS, it, other)
            return
        await set_count(s, other, other.count + count)
        await set_count(s, it, it.count - count)
        return
    # Nouvel objet dans la case vide
    await set_count(s, it, it.count - count)
    mgr = s.server.items
    low = await s.server.chars.insert_item(pl.guid, dst, it.entry, count)
    new = InvItem(low, dst, it.entry, count, mgr.build_values(low, it.entry, count, pl.guid))
    inv.items[dst] = new
    for packet in update_packets([create_block(new.guid, TYPEID_ITEM, UPDATEFLAG_ALL, (0, 0, 0, 0),
                                               s.server.uptime_ms(), new.values)]):
        await s.send(Opcode.SMSG_UPDATE_OBJECT, packet)
    base = F.PLAYER_FIELD_INV_SLOT_HEAD + 2 * dst
    pl.values.set_uint64(base, new.guid)
    await s.send(Opcode.SMSG_UPDATE_OBJECT, values_update_packet(pl.guid, pl.values, [base, base + 1]))
    log.info("%s separe %d x %d (case %d -> %d)", pl.name, count, it.entry, src, dst)


# ---------------------------------------------------------------------- detruire
async def handle_destroy_item(s: "WorldSession", p: PacketReader):
    bag, slot = read_bag_slot(p)
    count = p.uint8()
    it = s.inventory.items.get(slot) if bag == INVENTORY_SLOT_BAG_0 else None
    if it is None:
        await send_error(s, EQUIP_ERR_ITEM_NOT_FOUND)
        return
    entry, was_equipped = it.entry, slot < EQUIPMENT_END
    await s.inventory.remove(it, count if 0 < count < it.count else None)
    if was_equipped:
        field = F.PLAYER_VISIBLE_ITEM_1_0 + F.VISIBLE_ITEM_STRIDE * slot
        await s.server.world.send_to_viewers(s, Opcode.SMSG_UPDATE_OBJECT,
                                             values_update_packet(s.player.guid, s.player.values, [field]))
    log.info("%s detruit %s x %d", s.player.name, count or "tout", entry)
    await s.quests.on_items_changed()
