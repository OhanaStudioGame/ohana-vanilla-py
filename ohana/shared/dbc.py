"""
Lecteur de fichiers DBC (les "tables" du client : races, classes, modeles, sorts...).

Format WDBC, tres simple :
  en-tete (20 octets) : "WDBC", nb d'enregistrements, nb de champs, taille d'un enregistrement, taille du bloc de chaines
  puis les enregistrements (presque tous les champs font 4 octets : entier, flottant ou position d'une chaine)
  puis le bloc de chaines (textes termines par un octet nul)
"""
from __future__ import annotations

import struct
from pathlib import Path


class DBCFile:
    def __init__(self, path: Path):
        data = Path(path).read_bytes()
        magic, self.count, self.fields, self.record_size, string_size = struct.unpack_from("<4s4I", data)
        if magic != b"WDBC":
            raise ValueError("%s n'est pas un fichier DBC" % path)
        self._data = data
        self._strings = data[20 + self.count * self.record_size:]
        # On ne decode pas tout de suite : Spell.dbc fait 16 Mo (22 000 sorts x 173 champs).
        # On note seulement ou commence chaque enregistrement, et on le decode a la demande.
        # Attention : quelques DBC ont des champs d'un octet (ex. CharStartOutfit : race, classe, sexe).
        # On decoupe donc l'enregistrement en mots de 4 octets selon sa TAILLE, pas selon le nb de champs.
        self._words = self.record_size // 4
        self._offsets = {}
        self._cache = {}
        for i in range(self.count):
            offset = 20 + i * self.record_size
            self._offsets[struct.unpack_from("<I", data, offset)[0]] = offset   # 1er champ = identifiant

    def __contains__(self, key):
        return key in self._offsets

    def __iter__(self):
        return (self.get(key) for key in self._offsets)

    def get(self, key):
        row = self._cache.get(key)
        if row is None and key in self._offsets:
            row = self._cache[key] = struct.unpack_from("<%dI" % self._words, self._data, self._offsets[key])
        return row

    def uint(self, key, field) -> int:
        return self.get(key)[field]

    def int(self, key, field) -> int:
        v = self.get(key)[field]
        return v - (1 << 32) if v & 0x80000000 else v

    def float(self, key, field) -> float:
        return struct.unpack("<f", struct.pack("<I", self.get(key)[field]))[0]

    def string(self, key, field) -> str:
        offset = self.get(key)[field]
        end = self._strings.index(b"\0", offset)
        return self._strings[offset:end].decode("utf-8", "replace")
