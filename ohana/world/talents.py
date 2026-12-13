"""
Les talents (etape 17).

TOUT EST DANS DEUX DBC
  TalentTab.dbc : les 3 arbres de chaque classe (colonne 12 = masque de classes, 13 = ordre de l'onglet)
  Talent.dbc    : chaque talent = arbre, LIGNE (0-6), colonne, et jusqu'a 5 RANGS (colonnes 4-8 :
                  un sort par rang), le talent prerequis (13) et son rang (16), un sort prerequis (20)

UN TALENT, C'EST UN SORT
  Apprendre « Boule de feu amelioree » rang 2, c'est apprendre le sort 12338 (et oublier le rang 1, 11069).
  Le client voit dans le grimoire quels sorts de rang on connait et en deduit l'affichage des arbres.
  Le nombre de points libres est un simple champ : PLAYER_CHARACTER_POINTS1 = (niveau - 9) - points depenses.

LES REGLES (Player::LearnTalent)
  - un point libre, un talent de sa classe, le rang precedent deja appris ;
  - LIGNE x 5 points depenses dans cet arbre pour acceder a la ligne (5 pour la 2e ligne, 10 pour la 3e...) ;
  - le talent prerequis (fleche dans l'arbre) au bon rang, et le sort prerequis s'il y en a un.

LES PAQUETS
  CMSG_LEARN_TALENT (talent, rang demande)  -> SMSG_REMOVED_SPELL (ancien rang) + SMSG_LEARNED_SPELL (nouveau)
  Oublier ses talents : le maitre propose « Je veux oublier mes talents » (choix de type 16)
      -> MSG_TALENT_WIPE_CONFIRM (guid du maitre, prix) : le client affiche la fenetre de confirmation
      <- MSG_TALENT_WIPE_CONFIRM (guid) : on retire tous les rangs et on rend les points.
  Prix : 1 po, puis 5, 10, puis +5 po a chaque fois (50 po au plus).

Simplification : la plupart des talents passifs modifient d'autres sorts (« -0,5 s d'incantation pour
Boule de feu »...) : ils s'apprennent et s'affichent, mais leurs effets ne sont pas encore appliques.
Les talents actifs (Explosion pyrotechnique, Hemorragie...) se lancent comme les autres sorts.
"""
from __future__ import annotations

import logging
import struct
from typing import TYPE_CHECKING

from ..shared.bytebuf import PacketReader
from . import update_fields as F
from .opcodes import Opcode
from .update import values_update_packet

if TYPE_CHECKING:
    from .session import WorldSession

log = logging.getLogger("world")

MAX_TALENT_RANK = 5
T_TAB, T_ROW, T_RANKS, T_DEPENDS_ON, T_DEPENDS_RANK, T_DEPENDS_SPELL = 1, 2, 4, 13, 16, 20
TAB_CLASS_MASK = 12
GOLD = 10000
MIN_TALENT_LEVEL = 10


def class_talents(s: "WorldSession") -> list:
    """Les talents de la classe du joueur."""
    gd = s.server.gamedata
    bit = 1 << (s.player.cls - 1)
    return [t for t in gd.talents if (gd.talent_tabs.get(t[T_TAB]) or (0,) * 13)[TAB_CLASS_MASK] & bit]


def current_rank(s: "WorldSession", t) -> int:
    """0 = pas appris, sinon le rang (1-5)."""
    for k in range(MAX_TALENT_RANK - 1, -1, -1):
        if t[T_RANKS + k] and t[T_RANKS + k] in s.known_spells:
            return k + 1
    return 0


def spent_points(s: "WorldSession", tab: int | None = None) -> int:
    return sum(current_rank(s, t) for t in class_talents(s) if tab is None or t[T_TAB] == tab)


def free_points(s: "WorldSession") -> int:
    return max(0, max(0, s.player.level - 9) - spent_points(s))


async def update_points(s: "WorldSession"):
    pl = s.player
    pl.values.set_uint32(F.PLAYER_CHARACTER_POINTS1, free_points(s))
    await s.send(Opcode.SMSG_UPDATE_OBJECT, values_update_packet(pl.guid, pl.values, [F.PLAYER_CHARACTER_POINTS1]))


async def forget_spell(s: "WorldSession", spell: int):
    s.known_spells.discard(spell)
    await s.server.chars.remove_spell(s.player.guid, spell)
    await s.send(Opcode.SMSG_REMOVED_SPELL, struct.pack("<H", spell))


async def handle_learn_talent(s: "WorldSession", p: PacketReader):
    from .spells import spell_name
    from .trainers import learn_spell
    talent_id, rank = p.uint32(), p.uint32()
    gd = s.server.gamedata
    t = gd.talents.get(talent_id)
    if t is None or rank >= MAX_TALENT_RANK or t not in class_talents(s):
        return
    have = current_rank(s, t)
    if have >= rank + 1 or free_points(s) < rank + 1 - have:
        return
    # La fleche de l'arbre : un autre talent au bon rang
    if t[T_DEPENDS_ON]:
        dep = gd.talents.get(t[T_DEPENDS_ON])
        if dep is not None and not any(dep[T_RANKS + i] and dep[T_RANKS + i] in s.known_spells
                                       for i in range(t[T_DEPENDS_RANK], MAX_TALENT_RANK)):
            return
    if t[T_DEPENDS_SPELL] and t[T_DEPENDS_SPELL] not in s.known_spells:
        return
    # La ligne : 5 points par ligne deja depenses dans cet arbre
    if spent_points(s, t[T_TAB]) < t[T_ROW] * MAX_TALENT_RANK:
        return
    spell = t[T_RANKS + rank]
    if not spell or spell in s.known_spells:
        return
    for k in range(MAX_TALENT_RANK):                   # l'ancien rang est oublie
        old = t[T_RANKS + k]
        if old and old != spell and old in s.known_spells:
            await forget_spell(s, old)
    await learn_spell(s, spell)
    await update_points(s)
    log.info("%s : talent %s rang %d (%d point(s) libre(s))", s.player.name, spell_name(gd, spell), rank + 1,
             free_points(s))


# ---------------------------------------------------------------------- oublier ses talents
def reset_cost(previous: int) -> int:
    """Player::resetTalentsCost : 1 po, puis 5, 10, puis +5 po a chaque fois, 50 po au plus."""
    if previous < 1 * GOLD:
        return 1 * GOLD
    if previous < 5 * GOLD:
        return 5 * GOLD
    if previous < 10 * GOLD:
        return 10 * GOLD
    return min(50 * GOLD, previous + 5 * GOLD)


async def ask_wipe(s: "WorldSession", guid: int):
    """Le choix « Oui, je le veux » du maitre : la fenetre de confirmation avec le prix."""
    if not spent_points(s):
        await s.send(Opcode.MSG_TALENT_WIPE_CONFIRM, struct.pack("<QI", 0, 0))    # « Vous n'avez aucun talent »
        return
    await s.send(Opcode.MSG_TALENT_WIPE_CONFIRM, struct.pack("<QI", guid, reset_cost(s.talent_reset_cost)))


async def handle_wipe_confirm(s: "WorldSession", p: PacketReader):
    from .trainers import is_trainer_of, trainer_creature
    guid = p.uint64()
    c, t = trainer_creature(s, guid)
    if c is None or not is_trainer_of(t, s) or t["TrainerType"] != 0 or s.player.level < MIN_TALENT_LEVEL:
        return
    if not spent_points(s):
        await s.send(Opcode.MSG_TALENT_WIPE_CONFIRM, struct.pack("<QI", 0, 0))
        return
    cost = reset_cost(s.talent_reset_cost)
    if s.inventory.money < cost:
        await s.send(Opcode.SMSG_BUY_FAILED, struct.pack("<QIB", guid, 0, 2))      # « Pas assez d'argent »
        return
    for tal in class_talents(s):
        for k in range(MAX_TALENT_RANK):
            if tal[T_RANKS + k] and tal[T_RANKS + k] in s.known_spells:
                await forget_spell(s, tal[T_RANKS + k])
    await s.inventory.modify_money(-cost)
    s.talent_reset_cost = cost
    await s.server.chars.set_talent_reset_cost(s.player.guid, cost)
    await update_points(s)
    await s.send(Opcode.SMSG_PLAY_SPELL_VISUAL, struct.pack("<QI", s.player.guid, 0xB3))
    log.info("%s oublie ses talents pour %d po", s.player.name, cost // GOLD)
