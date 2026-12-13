"""
Le joueur en jeu : ses champs de mise a jour, calcules a partir du personnage enregistre
et des tables de CMaNGOS (statistiques de niveau, modele 3D...).
"""
from __future__ import annotations

from dataclasses import dataclass, field

from . import update_fields as F
from .update import UpdateValues


@dataclass
class Player:
    guid: int
    name: str
    race: int
    cls: int
    gender: int
    level: int
    map: int
    zone: int
    x: float
    y: float
    z: float
    o: float
    char: dict = field(repr=False, default_factory=dict)
    values: UpdateValues | None = field(repr=False, default=None)
    move_flags: int = 0
    run_speed: float = 7.0
    instance: int = 0                                # copie de donjon ou l'on se trouve (etape 28)                           # course : 7 m/s, plus a cheval (etape 18)

    def distance_to(self, other: "Player") -> float:
        return ((self.x - other.x) ** 2 + (self.y - other.y) ** 2 + (self.z - other.z) ** 2) ** 0.5


# Champs prives : envoyes au joueur lui-meme, jamais aux autres (CMaNGOS fait pareil avec ses UF_FLAG_PRIVATE)
PRIVATE_FIELDS = {F.UNIT_FIELD_STAT0 + i for i in range(5)} | {
    F.UNIT_FIELD_BASE_HEALTH, F.UNIT_FIELD_BASE_MANA, F.PLAYER_XP, F.PLAYER_NEXT_LEVEL_XP,
    F.PLAYER_FIELD_COINAGE, F.PLAYER_FIELD_WATCHED_FACTION_INDEX, F.PLAYER_AMMO_ID} | {
    F.PLAYER_FIELD_INV_SLOT_HEAD + i for i in range(2 * 69)}     # les guids de tes objets (et de ta banque) : prives


def health_from_stamina(sta: int) -> int:
    # Formules de CMaNGOS : les 20 premiers points valent 1, les suivants 10 (vie) ou 15 (mana)
    return sta if sta < 20 else 20 + (sta - 20) * 10


def mana_from_intellect(inte: int) -> int:
    return inte if inte < 20 else 20 + (inte - 20) * 15


async def build_player_values(p: Player, gd, world_db) -> UpdateValues:
    c = p.char
    v = UpdateValues(F.PLAYER_END)

    # --- objet
    v.set_uint64(F.OBJECT_FIELD_GUID, p.guid)
    v.set_uint32(F.OBJECT_FIELD_TYPE, F.TYPEMASK_OBJECT | F.TYPEMASK_UNIT | F.TYPEMASK_PLAYER)
    display = gd.race_display_id(p.race, p.gender)
    v.set_float(F.OBJECT_FIELD_SCALE_X, gd.display_scale(display))

    # --- statistiques de niveau (tables de la base du monde de CMaNGOS)
    st = await world_db.query_one("SELECT str, agi, sta, inte, spi FROM player_levelstats"
                                  " WHERE race = %s AND class = %s AND level = %s", (p.race, p.cls, p.level)) \
        or {"str": 20, "agi": 20, "sta": 20, "inte": 20, "spi": 20}
    base = await world_db.query_one("SELECT basehp, basemana FROM player_classlevelstats"
                                    " WHERE class = %s AND level = %s", (p.cls, p.level)) \
        or {"basehp": 20, "basemana": 0}
    xp = await world_db.query_one("SELECT xp_for_next_level FROM player_xp_for_level WHERE lvl = %s", (p.level,))
    model = await world_db.query_one("SELECT bounding_radius, combat_reach FROM creature_model_info"
                                     " WHERE modelid = %s", (display,)) \
        or {"bounding_radius": 0.389, "combat_reach": 1.5}

    max_hp = base["basehp"] + health_from_stamina(st["sta"])
    power_type = gd.class_power_type(p.cls)

    # --- unite
    v.set_uint32(F.UNIT_FIELD_HEALTH, max_hp)
    v.set_uint32(F.UNIT_FIELD_MAXHEALTH, max_hp)
    if power_type == F.POWER_MANA:
        mana = base["basemana"] + mana_from_intellect(st["inte"])
        v.set_uint32(F.UNIT_FIELD_POWER1, mana)
        v.set_uint32(F.UNIT_FIELD_MAXPOWER1, mana)
    elif power_type == F.POWER_RAGE:
        v.set_uint32(F.UNIT_FIELD_MAXPOWER2, 1000)        # la rage est stockee x10 (100 affiche)
    elif power_type == F.POWER_ENERGY:
        v.set_uint32(F.UNIT_FIELD_POWER4, 100)
        v.set_uint32(F.UNIT_FIELD_MAXPOWER4, 100)
    v.set_uint32(F.UNIT_FIELD_LEVEL, p.level)
    v.set_uint32(F.UNIT_FIELD_FACTIONTEMPLATE, gd.race_faction(p.race))
    v.set_bytes(F.UNIT_FIELD_BYTES_0, p.race, p.cls, p.gender, power_type)
    v.set_uint32(F.UNIT_FIELD_FLAGS, F.UNIT_FLAG_PLAYER_CONTROLLED)
    for idx in (F.UNIT_FIELD_BASEATTACKTIME, F.UNIT_FIELD_OFFHANDATTACKTIME, F.UNIT_FIELD_RANGEDATTACKTIME):
        v.set_uint32(idx, 2000)
    v.set_float(F.UNIT_FIELD_BOUNDINGRADIUS, model["bounding_radius"])
    v.set_float(F.UNIT_FIELD_COMBATREACH, model["combat_reach"])
    v.set_uint32(F.UNIT_FIELD_DISPLAYID, display)
    v.set_uint32(F.UNIT_FIELD_NATIVEDISPLAYID, display)
    if power_type in (F.POWER_RAGE, F.POWER_MANA):
        v.set_bytes(F.UNIT_FIELD_BYTES_1, 0, 0xEE)
    v.set_float(F.UNIT_MOD_CAST_SPEED, 1.0)
    for i, key in enumerate(("str", "agi", "sta", "inte", "spi")):
        v.set_uint32(F.UNIT_FIELD_STAT0 + i, st[key])
    v.set_uint32(F.UNIT_FIELD_BASE_HEALTH, base["basehp"])
    v.set_uint32(F.UNIT_FIELD_BASE_MANA, base["basemana"])
    v.set_bytes(F.UNIT_FIELD_BYTES_2, 0, F.UNIT_BYTE2_FLAG_SUPPORTABLE | F.UNIT_BYTE2_FLAG_UNK5)

    # --- joueur
    v.set_bytes(F.PLAYER_BYTES, c["skin"], c["face"], c["hair_style"], c["hair_color"])
    v.set_bytes(F.PLAYER_BYTES_2, c["facial_hair"], 0, c.get("bank_slots", 0), F.REST_STATE_NORMAL)   # 3e octet : sacs de banque achetes
    v.set_bytes(F.PLAYER_BYTES_3, p.gender)
    v.set_uint32(F.PLAYER_NEXT_LEVEL_XP, xp["xp_for_next_level"] if xp else 400)
    v.set_uint32(F.PLAYER_FIELD_WATCHED_FACTION_INDEX, 0xFFFFFFFF)
    return v
