"""
Les objets : modeles (item_template), equipement de depart, champs de mise a jour, fiche d'objet.

L'INVENTAIRE D'UN JOUEUR 1.12 (numeros d'emplacement)
   0-18  equipement : 0 tete, 1 cou, 2 epaules, 3 chemise, 4 torse, 5 taille, 6 jambes, 7 pieds,
         8 poignets, 9 mains, 10-11 doigts, 12-13 bijoux, 14 dos, 15 main droite, 16 main gauche,
         17 distance, 18 tabard
  19-22  emplacements de sacs
  23-38  le sac a dos (16 cases)

UN OBJET EST UN OBJET DU JEU
  Comme un joueur ou un PNJ, chaque objet a un GUID (0x4000 << 48 | numero) et ses propres
  champs (proprietaire, quantite, durabilite, charges...). Le joueur, lui, ne stocke que le GUID
  de l'objet range dans chacun de ses emplacements (PLAYER_FIELD_INV_SLOT_HEAD + 2 x emplacement),
  plus le numero du modele des objets EQUIPES (PLAYER_VISIBLE_ITEM_x_0) : c'est ce que voient les
  autres joueurs pour dessiner ta tenue.
"""
from __future__ import annotations

import logging
import struct

from ..shared.bytebuf import PacketWriter
from . import update_fields as F
from .update import UpdateValues

log = logging.getLogger("world")

BACKPACK_START, BACKPACK_END = 23, 39
EQUIPMENT_END = 19
BAG_SLOT_START, BAG_SLOT_END = 19, 23          # les 4 emplacements de sacs
BANK_SLOT_START, BANK_SLOT_END = 39, 63        # les 24 cases de la banque (etape 27)
BANK_BAG_SLOT_START, BANK_BAG_SLOT_END = 63, 69  # les 6 emplacements de sacs de banque (a acheter)
INVENTORY_SLOT_BAG_0 = 255                     # « le sac » du joueur lui-meme (equipement + sac a dos)
INVTYPE_BAG = 18


# Une POSITION dit ou est un objet, avec un seul entier (c'est aussi la colonne `slot` de la base) :
#   0-38      directement sur le joueur (equipement, sacs equipes, sac a dos)
#   39-68     la banque : 24 cases (39-62) et 6 emplacements de sacs de banque (63-68)
#   1900-2235 dans un sac : emplacement du sac x 100 + case (ex. 2003 = 4e case du sac en 20)
def position(bag: int, slot: int) -> int:
    return slot if bag == INVENTORY_SLOT_BAG_0 else bag * 100 + slot


def bag_and_slot(pos: int) -> tuple[int, int]:
    return (INVENTORY_SLOT_BAG_0, pos) if pos < 100 else (pos // 100, pos % 100)


def is_bag_slot(slot: int) -> bool:
    """Un emplacement qui peut contenir un sac : 19-22 sur le joueur, 63-68 a la banque."""
    return BAG_SLOT_START <= slot < BAG_SLOT_END or BANK_BAG_SLOT_START <= slot < BANK_BAG_SLOT_END

# InventoryType (item_template) -> emplacements d'equipement possibles, dans l'ordre de preference
SLOTS_BY_INVENTORY_TYPE = {
    1: [0], 2: [1], 3: [2], 4: [3], 5: [4], 20: [4], 6: [5], 7: [6], 8: [7], 9: [8], 10: [9],
    11: [10, 11], 12: [12, 13], 16: [14], 13: [15, 16], 21: [15], 17: [15], 14: [16], 22: [16], 23: [16],
    15: [17], 25: [17], 26: [17], 28: [17], 19: [18], 18: [19, 20, 21, 22],
}
INVTYPE_AMMO = 24
ITEM_CLASS_CONSUMABLE, ITEM_SUBCLASS_FOOD = 0, 5
BIND_WHEN_PICKED_UP = 1
ITEM_FLAG_BOUND = 0x01


def item_guid(low: int) -> int:
    return (F.HIGHGUID_ITEM << 48) | low


class ItemManager:
    def __init__(self, world_db, gamedata):
        self.db = world_db
        self.gamedata = gamedata
        self.templates: dict[int, dict] = {}
        self.letter_texts: dict[int, int] = {}          # Lettre copiee d'un courrier : numero -> texte (etape 25)

    async def load_templates(self, entries):
        missing = [e for e in set(entries) if e and e not in self.templates]
        if not missing:
            return
        marks = ", ".join(["%s"] * len(missing))
        rows = await self.db.query(
            "SELECT t.*, l.name_loc1, l.name_loc2, l.name_loc3, l.name_loc4, l.name_loc5, l.name_loc6,"
            " l.name_loc7, l.description_loc1, l.description_loc2, l.description_loc3, l.description_loc4,"
            " l.description_loc5, l.description_loc6, l.description_loc7"
            " FROM item_template t LEFT JOIN locales_item l ON l.entry = t.entry"
            " WHERE t.entry IN (%s)" % marks, tuple(missing))
        for r in rows:
            self.templates[r["entry"]] = r

    # ------------------------------------------------------------------ equipement de depart
    async def starting_items(self, race: int, cls: int, gender: int) -> list[tuple[int, int]]:
        """[(entree, quantite)] : CharStartOutfit.dbc puis playercreateinfo_item."""
        wanted = race | (cls << 8) | (gender << 16)
        items = []
        for row in self.gamedata.start_outfits:
            if row[1] & 0xFFFFFF == wanted:
                for raw in row[2:14]:                         # 12 objets (entier signe, -1 = vide)
                    entry = struct.unpack("<i", struct.pack("<I", raw))[0]
                    if entry > 0:
                        items.append((entry, None))
                break
        for r in await self.db.query("SELECT itemid, amount FROM playercreateinfo_item WHERE race = %s AND class = %s",
                                     (race, cls)):
            items.append((r["itemid"], r["amount"]))
        await self.load_templates(e for e, _ in items)
        out = []
        for entry, amount in items:
            t = self.templates.get(entry)
            if t is None:
                log.warning("Objet de depart %d absent de item_template", entry)
                continue
            if amount is None:                                # quantite par defaut, comme CMaNGOS
                amount = max(1, t["BuyCount"])
                if t["class"] == ITEM_CLASS_CONSUMABLE and t["subclass"] == ITEM_SUBCLASS_FOOD:
                    if t["spellcategory_1"] == 11 and t["stackable"] > 4:      # nourriture
                        amount = 4
                    elif t["spellcategory_1"] == 59 and t["stackable"] > 2:    # boisson
                        amount = 2
            out.append((entry, amount))
        return out

    def place(self, entries: list[tuple[int, int]]) -> list[tuple[int, int, int]]:
        """Choisit un emplacement pour chaque objet : equipe si possible, sinon dans le sac a dos.
        -> [(emplacement, entree, quantite)]"""
        used, placed = set(), []
        for entry, count in entries:
            t = self.templates[entry]
            slot = next((s for s in SLOTS_BY_INVENTORY_TYPE.get(t["InventoryType"], []) if s not in used), None)
            if slot is None:
                slot = next((s for s in range(BACKPACK_START, BACKPACK_END) if s not in used), None)
            if slot is None:
                log.warning("Sac plein : objet %d non donne", entry)
                continue
            used.add(slot)
            placed.append((slot, entry, count))
        return placed

    # ------------------------------------------------------------------ champs de mise a jour
    def build_values(self, low: int, entry: int, count: int, owner_guid: int) -> UpdateValues:
        t = self.templates[entry]
        bag = t["InventoryType"] == INVTYPE_BAG
        v = UpdateValues(F.CONTAINER_END if bag else F.ITEM_END)
        v.set_uint64(F.OBJECT_FIELD_GUID, item_guid(low))
        v.set_uint32(F.OBJECT_FIELD_TYPE, F.TYPEMASK_OBJECT | F.TYPEMASK_ITEM | (F.TYPEMASK_CONTAINER if bag else 0))
        if bag:
            v.set_uint32(F.CONTAINER_FIELD_NUM_SLOTS, t["ContainerSlots"])
        v.set_uint32(F.OBJECT_FIELD_ENTRY, entry)
        v.set_float(F.OBJECT_FIELD_SCALE_X, 1.0)
        if entry == 5863:                                       # Charte de guilde : son numero (etape 23)
            v.set_uint32(F.ITEM_FIELD_ENCHANTMENT, low)
        if low in self.letter_texts:                            # une Lettre : son texte
            v.set_uint32(F.ITEM_FIELD_ITEM_TEXT_ID, self.letter_texts[low])
        v.set_uint64(F.ITEM_FIELD_OWNER, owner_guid)
        v.set_uint64(F.ITEM_FIELD_CONTAINED, owner_guid)        # range directement sur le joueur (pas dans un sac)
        v.set_uint32(F.ITEM_FIELD_STACK_COUNT, count)
        v.set_uint32(F.ITEM_FIELD_DURATION, t["Duration"])
        for i in range(5):
            charges = t["spellcharges_%d" % (i + 1)]
            if charges:
                v.set_uint32(F.ITEM_FIELD_SPELL_CHARGES + i, charges)
        if t["bonding"] == BIND_WHEN_PICKED_UP:
            v.set_uint32(F.ITEM_FIELD_FLAGS, ITEM_FLAG_BOUND)   # "Lie quand ramasse"
        v.set_uint32(F.ITEM_FIELD_DURABILITY, t["MaxDurability"])
        v.set_uint32(F.ITEM_FIELD_MAXDURABILITY, t["MaxDurability"])
        return v

    def type_id(self, entry: int) -> int:
        """TYPEID_CONTAINER pour un sac (meme range dans le sac a dos), sinon TYPEID_ITEM."""
        return F.TYPEID_CONTAINER if self.templates[entry]["InventoryType"] == INVTYPE_BAG else F.TYPEID_ITEM

    def enum_display(self, entry: int) -> tuple[int, int]:
        """(modele, type d'emplacement) pour l'ecran de selection des personnages."""
        t = self.templates.get(entry)
        return (t["displayid"], t["InventoryType"]) if t else (0, 0)

    def localized_name(self, t: dict, locale: str) -> str:
        """Le nom dans la langue du client (recherche a l'hotel des ventes)."""
        from .creatures import LOCALE_INDEX
        idx = LOCALE_INDEX.get(locale)
        return (idx and t.get("name_loc%d" % idx)) or t["name"]

    # ------------------------------------------------------------------ CMSG_ITEM_QUERY_SINGLE
    def query_response(self, entry: int, locale_index: int | None) -> bytes:
        t = self.templates.get(entry)
        if t is None:
            return struct.pack("<I", entry | 0x80000000)        # objet inconnu
        name, desc = t["name"], t["description"] or ""
        if locale_index:
            name = t.get("name_loc%d" % locale_index) or name
            desc = t.get("description_loc%d" % locale_index) or desc
        w = PacketWriter()
        w.uint32(entry).uint32(t["class"]).uint32(0 if t["class"] == ITEM_CLASS_CONSUMABLE else t["subclass"])
        w.cstring(name).uint8(0).uint8(0).uint8(0)
        for col in ("displayid", "Quality", "Flags", "BuyPrice", "SellPrice", "InventoryType", "AllowableClass",
                    "AllowableRace", "ItemLevel", "RequiredLevel", "RequiredSkill", "RequiredSkillRank",
                    "requiredspell", "requiredhonorrank", "RequiredCityRank", "RequiredReputationFaction"):
            w.uint32(t[col] & 0xFFFFFFFF)
        w.uint32(t["RequiredReputationRank"] if t["RequiredReputationFaction"] else 0)
        w.uint32(t["maxcount"]).uint32(t["stackable"]).uint32(t["ContainerSlots"])
        for i in range(1, 11):
            w.uint32(t["stat_type%d" % i]).uint32(t["stat_value%d" % i] & 0xFFFFFFFF)
        for i in range(1, 6):
            w.float(t["dmg_min%d" % i]).float(t["dmg_max%d" % i]).uint32(t["dmg_type%d" % i])
        for col in ("armor", "holy_res", "fire_res", "nature_res", "frost_res", "shadow_res", "arcane_res",
                    "delay", "ammo_type"):
            w.uint32(t[col])
        w.float(t["RangedModRange"])
        for i in range(1, 6):
            spell = t["spellid_%d" % i]
            if spell:
                w.uint32(spell).uint32(t["spelltrigger_%d" % i]).uint32(t["spellcharges_%d" % i] & 0xFFFFFFFF)
                w.uint32(t["spellcooldown_%d" % i] & 0xFFFFFFFF).uint32(t["spellcategory_%d" % i])
                w.uint32(t["spellcategorycooldown_%d" % i] & 0xFFFFFFFF)
            else:
                w.uint32(0).uint32(0).uint32(0).uint32(0xFFFFFFFF).uint32(0).uint32(0xFFFFFFFF)
        w.uint32(t["bonding"]).cstring(desc)
        for col in ("PageText", "LanguageID", "PageMaterial", "startquest", "lockid", "Material", "sheath",
                    "RandomProperty", "block", "itemset", "MaxDurability", "area", "Map", "BagFamily"):
            w.uint32(t[col] & 0xFFFFFFFF)
        return w.data()
