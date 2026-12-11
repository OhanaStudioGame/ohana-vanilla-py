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
                     create_object_packet)
from .update_fields import TYPEID_PLAYER

if TYPE_CHECKING:
    from .session import WorldSession

log = logging.getLogger("world")


class World:
    def __init__(self, server, visibility_distance: float = 100.0):
        self.server = server
        self.visibility = visibility_distance
        self.sessions: dict[int, "WorldSession"] = {}       # guid du joueur -> session

    # ------------------------------------------------------------------ entree / sortie
    async def add(self, s: "WorldSession"):
        self.sessions[s.player.guid] = s
        await self.update_visibility(s)

    async def remove(self, s: "WorldSession"):
        if s.player is None or s.player.guid not in self.sessions:
            return
        del self.sessions[s.player.guid]
        for guid in list(s.visible):
            other = self.sessions.get(guid)
            if other:
                other.visible.discard(s.player.guid)
                await other.send(Opcode.SMSG_DESTROY_OBJECT, struct.pack("<Q", s.player.guid))
        s.visible.clear()

    def online(self) -> list["WorldSession"]:
        return list(self.sessions.values())

    def find_by_name(self, name: str) -> "WorldSession | None":
        name = name.lower()
        return next((s for s in self.sessions.values() if s.player.name.lower() == name), None)

    # ------------------------------------------------------------------ visibilite
    def can_see(self, a: "WorldSession", b: "WorldSession") -> bool:
        return a.player.map == b.player.map and a.player.distance_to(b.player) <= self.visibility

    async def update_visibility(self, s: "WorldSession"):
        """A appeler quand un joueur arrive ou se deplace."""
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

    def create_for_others(self, s: "WorldSession") -> bytes:
        """SMSG_UPDATE_OBJECT d'un joueur tel que le voient les AUTRES : sans UPDATEFLAG_SELF,
        et sans ses champs prives (statistiques, experience, argent...)."""
        p = s.player
        return create_object_packet(p.guid, TYPEID_PLAYER, UPDATEFLAG_ALL | UPDATEFLAG_LIVING | UPDATEFLAG_HAS_POSITION,
                                    (p.x, p.y, p.z, p.o), self.server.uptime_ms(), p.values,
                                    update_type=UPDATETYPE_CREATE_OBJECT, move_flags=p.move_flags,
                                    exclude=PRIVATE_FIELDS)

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
            if other is s or (other.player.map == s.player.map and other.player.distance_to(s.player) <= distance):
                await other.send(opcode, payload)
