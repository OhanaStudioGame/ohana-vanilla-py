"""
Le monde partage : qui est en jeu, et qui voit qui.

Visibilite : chaque joueur "voit" les autres joueurs de la meme carte a moins de
`visibility_distance` metres. Quand deux joueurs entrent dans le champ de vision l'un de
l'autre, chacun recoit le SMSG_UPDATE_OBJECT de l'autre (creation) ; quand ils
s'eloignent, chacun recoit SMSG_DESTROY_OBJECT. CMaNGOS fait la meme chose avec une
grille de cellules pour aller vite ; ici on compare simplement toutes les distances,
largement suffisant pour quelques joueurs en local.
"""
from __future__ import annotations

import logging
import struct
from typing import TYPE_CHECKING

from .opcodes import Opcode
from .player import PRIVATE_FIELDS
from .update import (UPDATEFLAG_ALL, UPDATEFLAG_HAS_POSITION, UPDATEFLAG_LIVING, UPDATETYPE_CREATE_OBJECT,
                     create_block, create_object_packet, update_packets)
from .update_fields import TYPEID_PLAYER, TYPEID_UNIT

if TYPE_CHECKING:
    from .session import WorldSession

log = logging.getLogger("world")


class World:
    def __init__(self, server, visibility_distance: float = 100.0, creatures=None):
        self.server = server
        self.visibility = visibility_distance
        self.creatures = creatures                           # CreatureManager (PNJ et monstres)
        self.sessions: dict[int, "WorldSession"] = {}       # guid du joueur -> session

    # ------------------------------------------------------------------ entree / sortie
    async def add(self, s: "WorldSession"):
        self.sessions[s.player.guid] = s
        self.server.instances.on_enter(s)              # etape 28 : qui est dans quelle copie de donjon
        await self.update_visibility(s)

    async def remove(self, s: "WorldSession"):
        if s.player is None or s.player.guid not in self.sessions:
            return
        await self.server.duels.on_leave(s)             # etape 29 : partir = fuir le duel
        del self.sessions[s.player.guid]
        self.server.instances.on_leave(s)
        for guid in list(s.visible):
            other = self.sessions.get(guid)
            if other:
                other.visible.discard(s.player.guid)
                await other.send(Opcode.SMSG_DESTROY_OBJECT, struct.pack("<Q", s.player.guid))
        s.visible.clear()
        s.visible_creatures.clear()
        s.visible_gos.clear()

    def online(self) -> list["WorldSession"]:
        return list(self.sessions.values())

    def find_by_name(self, name: str) -> "WorldSession | None":
        name = name.lower()
        return next((s for s in self.sessions.values() if s.player.name.lower() == name), None)

    # ------------------------------------------------------------------ visibilite
    def can_see(self, a: "WorldSession", b: "WorldSession") -> bool:
        return (a.player.map, a.player.instance) == (b.player.map, b.player.instance) \
            and a.player.distance_to(b.player) <= self.visibility

    async def update_visibility(self, s: "WorldSession"):
        """A appeler quand un joueur arrive ou se deplace."""
        await self.update_creature_visibility(s)
        await self.server.gameobjects.update_visibility(s)       # portes, coffres, chaises... (etape 20)
        for other in self.online():
            if other is s:
                continue
            g, og = s.player.guid, other.player.guid
            visible = self.can_see(s, other)
            if visible and og not in s.visible:
                s.visible.add(og)
                other.visible.add(g)
                await s.send(Opcode.SMSG_UPDATE_OBJECT, self.create_for_others(other))
                await other.send(Opcode.SMSG_UPDATE_OBJECT, self.create_for_others(s))
                log.debug("%s et %s se voient", s.player.name, other.player.name)
            elif not visible and og in s.visible:
                s.visible.discard(og)
                other.visible.discard(g)
                await s.send(Opcode.SMSG_DESTROY_OBJECT, struct.pack("<Q", og))
                await other.send(Opcode.SMSG_DESTROY_OBJECT, struct.pack("<Q", g))
                log.debug("%s et %s ne se voient plus", s.player.name, other.player.name)

    async def update_creature_visibility(self, s: "WorldSession"):
        """Les creatures qui entrent dans le champ de vision sont creees chez le client (plusieurs par
        paquet) ; celles qui en sortent partent dans un bloc OUT_OF_RANGE_OBJECTS."""
        if self.creatures is None:
            return
        p = s.player
        near = self.creatures.nearby(p.map, p.x, p.y, p.z, self.visibility, p.instance)
        near_guids = {c.guid for c in near}
        new = [c for c in near if c.guid not in s.visible_creatures]
        gone = [g for g in s.visible_creatures if g not in near_guids]
        if not new and not gone:
            return
        await self.creatures.load_templates({c.entry for c in new})
        blocks = []
        now = self.server.uptime_ms()
        for c in new:
            if c.values is None:
                c.values = self.creatures.build_values(c, self.server.gamedata)
            if c.values is None:                     # modele introuvable dans creature_template
                continue
            blocks.append(create_block(c.guid, TYPEID_UNIT, UPDATEFLAG_ALL | UPDATEFLAG_LIVING | UPDATEFLAG_HAS_POSITION,
                                       (c.x, c.y, c.z, c.o), now, c.values, update_type=UPDATETYPE_CREATE_OBJECT))
            s.visible_creatures.add(c.guid)
        s.visible_creatures.difference_update(gone)
        for packet in update_packets(blocks, gone):
            await s.send(Opcode.SMSG_UPDATE_OBJECT, packet)
        log.debug("%s : %d creature(s) apparue(s), %d hors de vue (%d visibles)", p.name, len(blocks), len(gone),
                  len(s.visible_creatures))

    def create_for_others(self, s: "WorldSession") -> bytes:
        """SMSG_UPDATE_OBJECT d'un joueur tel que le voient les AUTRES : sans UPDATEFLAG_SELF,
        et sans ses champs prives (statistiques, experience, argent...)."""
        p = s.player
        return create_object_packet(p.guid, TYPEID_PLAYER, UPDATEFLAG_ALL | UPDATEFLAG_LIVING | UPDATEFLAG_HAS_POSITION,
                                    (p.x, p.y, p.z, p.o), self.server.uptime_ms(), p.values,
                                    update_type=UPDATETYPE_CREATE_OBJECT, move_flags=p.move_flags,
                                    exclude=PRIVATE_FIELDS, run_speed=p.run_speed)

    # ------------------------------------------------------------------ diffusion
    async def send_to_viewers(self, s: "WorldSession", opcode: int, payload: bytes, include_self=False):
        """Envoie un paquet a tous les joueurs qui voient `s`."""
        if include_self:
            await s.send(opcode, payload)
        for guid in list(s.visible):
            other = self.sessions.get(guid)
            if other:
                await other.send(opcode, payload)

    async def send_in_range(self, s: "WorldSession", distance: float, opcode: int, payload: bytes):
        """Envoie a soi-meme et a tous les joueurs de la meme carte a moins de `distance` metres (chat)."""
        for other in self.online():
            if other is s or ((other.player.map, other.player.instance) == (s.player.map, s.player.instance)
                              and other.player.distance_to(s.player) <= distance):
                await other.send(opcode, payload)
