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

Les sacs (etape 14) : un sac equipe en 19-22 ajoute des cases ; position = emplacement du sac x 100 + case.
Pas encore gere : les munitions, la banque.
"""
from __future__ import annotations

import logging
import struct
from typing import TYPE_CHECKING

from ..shared.bytebuf import PacketReader
from . import update_fields as F
from .inventory import InvItem
from .items import (BANK_BAG_SLOT_END, BANK_BAG_SLOT_START, is_bag_slot)
from .items import (BACKPACK_END, BACKPACK_START, BAG_SLOT_END, BAG_SLOT_START, EQUIPMENT_END, INVTYPE_BAG,
                    ITEM_FLAG_BOUND, SLOTS_BY_INVENTORY_TYPE, position)
from .opcodes import Opcode
from .update import values_update_packet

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
EQUIP_ERR_BAG_FULL = 4
EQUIP_ERR_NONEMPTY_BAG_OVER_OTHER_BAG = 5      # « Impossible de mettre un sac non vide dans un sac »
EQUIP_ERR_ITEM_DOESNT_GO_INTO_BAG = 15         # mauvais type de sac (carquois, sac d'ames...)
EQUIP_ERR_CAN_ONLY_DO_WITH_EMPTY_BAGS = 31     # « Vous ne pouvez faire cela qu'avec des sacs vides »
EQUIP_ERR_NOT_A_BAG = 30                       # (etape 27) seul un sac va dans un emplacement de sac de banque
EQUIP_ERR_MUST_PURCHASE_THAT_BAG_SLOT = 34     # « Vous devez acheter cet emplacement de sac »
EQUIP_ERR_TOO_FAR_AWAY_FROM_BANK = 35
EQUIP_ERR_BANK_FULL = 51


async def send_error(s: "WorldSession", code: int, it: InvItem | None = None, it2: InvItem | None = None,
                     required_level: int = 0):
    data = struct.pack("<B", code)
    if code == EQUIP_ERR_CANT_EQUIP_LEVEL_I:
        data += struct.pack("<I", required_level)
    data += struct.pack("<QQB", it.guid if it else 0, it2.guid if it2 else 0, 0)
    await s.send(Opcode.SMSG_INVENTORY_CHANGE_FAILURE, data)


def template(s: "WorldSession", it: InvItem) -> dict:
    return s.server.items.templates[it.entry]


def valid_pos(s: "WorldSession", pos: int) -> bool:
    """Equipement, emplacements de sacs, sac a dos, une case d'un sac equipe ; la banque si on est au banquier."""
    if 0 <= pos < BAG_SLOT_END or s.inventory.is_storage(pos):
        return True
    from .bank import at_bank
    return s.inventory.is_bank_any(pos) and at_bank(s)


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
    inv = s.inventory
    changes = {}
    old = {it.slot for it, _ in moves}
    for it, _new in moves:
        if inv.items.get(it.slot) is it:
            del inv.items[it.slot]
    for it, new_pos in moves:
        it.slot = new_pos
        inv.items[new_pos] = it
    await s.server.chars.move_items([(it.low, new_pos) for it, new_pos in moves])
    for pos in sorted(old | {p for _, p in moves}):          # chaque case touchee : son nouveau contenu
        inv.link(pos, inv.items.get(pos), changes)
    for it, new_pos in moves:
        if new_pos < EQUIPMENT_END and template(s, it)["bonding"] == BIND_WHEN_EQUIPPED \
                and not it.values.get(F.ITEM_FIELD_FLAGS) & ITEM_FLAG_BOUND:
            # « Lie quand equipe » : desormais lie au personnage
            it.values.set_uint32(F.ITEM_FIELD_FLAGS, it.values.get(F.ITEM_FIELD_FLAGS) | ITEM_FLAG_BOUND)
            changes.setdefault(it.guid, (it.values, []))[1].append(F.ITEM_FIELD_FLAGS)
    await inv.send_changes(changes)


async def set_count(s: "WorldSession", it: InvItem, count: int):
    it.count = count
    it.values.set_uint32(F.ITEM_FIELD_STACK_COUNT, count)
    await s.server.chars.set_item_count(it.low, count)
    await s.send(Opcode.SMSG_UPDATE_OBJECT, values_update_packet(it.guid, it.values, [F.ITEM_FIELD_STACK_COUNT]))


def check_place(s: "WorldSession", it: InvItem, dst: int, src: int) -> int:
    """0 si `it` (venant de `src`) peut aller en `dst`, sinon le code d'erreur."""
    inv, t = s.inventory, template(s, it)
    is_bag = t["InventoryType"] == INVTYPE_BAG
    if dst < EQUIPMENT_END or BAG_SLOT_START <= dst < BAG_SLOT_END:
        err = check_equip(s, t, dst)                      # un sac ne va que dans 19-22, une epee en main...
        if err:
            return err
    if BANK_BAG_SLOT_START <= dst < BANK_BAG_SLOT_END:   # emplacement de sac de banque (etape 27)
        if not is_bag:
            return EQUIP_ERR_NOT_A_BAG
        if dst - BANK_BAG_SLOT_START >= s.player.values.get_byte(F.PLAYER_BYTES_2, 2):
            return EQUIP_ERR_MUST_PURCHASE_THAT_BAG_SLOT
    if dst >= 100:                                        # dans un sac
        bag_slot = dst // 100
        if is_bag and is_bag_slot(src) and (src == bag_slot or inv.bag_contents(src)):
            return EQUIP_ERR_NONEMPTY_BAG_OVER_OTHER_BAG      # un sac dans lui-meme, ou un sac plein
        if not inv.fits_bag(it.entry, bag_slot):
            return EQUIP_ERR_ITEM_DOESNT_GO_INTO_BAG
    if is_bag_slot(src) and is_bag and dst != src and inv.bag_contents(src):
        return EQUIP_ERR_CAN_ONLY_DO_WITH_EMPTY_BAGS      # on ne deplace pas un sac plein
    return 0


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
    if not valid_pos(s, src) or not valid_pos(s, dst):
        far = inv.is_bank_any(src) or inv.is_bank_any(dst)           # la banque, mais plus devant le banquier
        await send_error(s, EQUIP_ERR_TOO_FAR_AWAY_FROM_BANK if far else EQUIP_ERR_ITEMS_CANT_BE_SWAPPED, it, other)
        return
    t = template(s, it)

    # 1. Meme objet empilable dans les sacs : on complete la pile cible
    stack = max(1, t["stackable"])
    if other and other.entry == it.entry and stack > 1 and inv.is_container_pos(src) and inv.is_container_pos(dst) \
            and other.count < stack:
        n = min(stack - other.count, it.count)
        await set_count(s, other, other.count + n)
        if n == it.count:
            await inv.remove(it)
        else:
            await set_count(s, it, it.count - n)
        log.info("%s empile %d x %d", s.player.name, n, it.entry)
        return

    # 2. Les regles, dans les deux sens de l'echange
    err = check_place(s, it, dst, src)
    if err:
        await send_error(s, err, it, other, t["RequiredLevel"])
        return
    if other:
        err = check_place(s, other, src, dst)
        if err:
            await send_error(s, err, other, it, template(s, other)["RequiredLevel"])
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
        # Comme dans le vrai jeu : l'objet de la main gauche retourne tout seul dans un sac
        free = inv.free_slots(offhand.entry) + ([src] if inv.is_storage(src) and not other else [])
        if not free:
            await send_error(s, EQUIP_ERR_INVENTORY_FULL, it, offhand)
            return
        moves.append((offhand, free[0]))

    await apply_moves(s, moves)
    log.info("%s deplace %d : %d -> %d%s", s.player.name, it.entry, src, dst,
             " (echange avec %d)" % other.entry if other else "")


def read_pos(s: "WorldSession", p: PacketReader) -> int:
    """(sac, case) -> position. Sac 255 = le joueur, 19-22 = un sac equipe."""
    bag, slot = p.uint8(), p.uint8()
    if bag != INVENTORY_SLOT_BAG_0 and not is_bag_slot(bag):          # 19-22, ou 63-68 a la banque
        return -1
    return position(bag, slot)


async def handle_swap_inv_item(s: "WorldSession", p: PacketReader):
    src, dst = p.uint8(), p.uint8()
    await move(s, src, dst)


async def handle_swap_item(s: "WorldSession", p: PacketReader):
    dst = read_pos(s, p)
    src = read_pos(s, p)
    if src < 0 or dst < 0:
        await send_error(s, EQUIP_ERR_ITEMS_CANT_BE_SWAPPED)
        return
    await move(s, src, dst)


async def handle_autoequip_item(s: "WorldSession", p: PacketReader):
    """Clic droit sur un objet d'un sac : on choisit le bon emplacement."""
    src = read_pos(s, p)
    it = s.inventory.items.get(src)
    if it is None:
        await send_error(s, EQUIP_ERR_ITEM_NOT_FOUND)
        return
    t = template(s, it)
    options = SLOTS_BY_INVENTORY_TYPE.get(t["InventoryType"], [])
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
    """Objet depose sur l'icone d'un sac : premiere case libre de ce sac."""
    src = read_pos(s, p)
    dst_bag = p.uint8()
    inv = s.inventory
    it = inv.items.get(src)
    if it is None:
        await send_error(s, EQUIP_ERR_ITEM_NOT_FOUND)
        return
    if dst_bag == INVENTORY_SLOT_BAG_0:
        free = [x for x in range(BACKPACK_START, BACKPACK_END) if x not in inv.items]
    elif inv.bag(dst_bag) and dst_bag != src:
        positions = inv.bank_positions(it.entry) if dst_bag >= BANK_BAG_SLOT_START else inv.free_slots(it.entry)
        free = [x for x in positions if x // 100 == dst_bag and x not in inv.items]
    else:
        await send_error(s, EQUIP_ERR_ITEMS_CANT_BE_SWAPPED, it)
        return
    if (dst_bag == INVENTORY_SLOT_BAG_0 and BACKPACK_START <= src < BACKPACK_END) or src // 100 == dst_bag:
        return                                         # deja dans ce sac
    if not free:
        await send_error(s, EQUIP_ERR_BAG_FULL if dst_bag != INVENTORY_SLOT_BAG_0 else EQUIP_ERR_INVENTORY_FULL, it)
        return
    await move(s, src, free[0])


# ---------------------------------------------------------------------- separer une pile
async def handle_split_item(s: "WorldSession", p: PacketReader):
    src = read_pos(s, p)
    dst = read_pos(s, p)
    count = p.uint8()
    inv, pl = s.inventory, s.player
    it = inv.items.get(src)
    if it is None:
        await send_error(s, EQUIP_ERR_ITEM_NOT_FOUND)
        return
    if dst < 0 or not valid_pos(s, dst) or not inv.is_container_pos(dst) or src == dst \
            or (dst >= 100 and not inv.fits_bag(it.entry, dst // 100)):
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
    changes = {}
    inv.link(dst, new, changes)
    for packet in inv.create_packets([new]):
        await s.send(Opcode.SMSG_UPDATE_OBJECT, packet)
    changes.pop(new.guid, None)
    await inv.send_changes(changes)
    log.info("%s separe %d x %d (case %d -> %d)", pl.name, count, it.entry, src, dst)


# ---------------------------------------------------------------------- detruire
async def handle_destroy_item(s: "WorldSession", p: PacketReader):
    pos = read_pos(s, p)
    count = p.uint8()
    inv = s.inventory
    it = inv.items.get(pos)
    if it is None:
        await send_error(s, EQUIP_ERR_ITEM_NOT_FOUND)
        return
    if BAG_SLOT_START <= pos < BAG_SLOT_END and inv.bag_contents(pos):
        await send_error(s, EQUIP_ERR_CAN_ONLY_DO_WITH_EMPTY_BAGS, it)
        return
    entry = it.entry
    await inv.remove(it, count if 0 < count < it.count else None)
    log.info("%s detruit %s x %d", s.player.name, count or "tout", entry)
    await s.quests.on_items_changed()
