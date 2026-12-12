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
        self._rows = {}
        # Attention : quelques DBC ont des champs d'un octet (ex. CharStartOutfit : race, classe, sexe).
        # On decoupe donc l'enregistrement en mots de 4 octets selon sa TAILLE, pas selon le nb de champs.
        words = self.record_size // 4
        for i in range(self.count):
            row = struct.unpack_from("<%dI" % words, data, 20 + i * self.record_size)
            self._rows[row[0]] = row                 # le 1er champ est toujours l'identifiant

    def __contains__(self, key):
        return key in self._rows

    def __iter__(self):
        return iter(self._rows.values())

    def get(self, key):
        return self._rows.get(key)

    def uint(self, key, field) -> int:
        return self._rows[key][field]

    def float(self, key, field) -> float:
        return struct.unpack("<f", struct.pack("<I", self._rows[key][field]))[0]

    def string(self, key, field) -> str:
        offset = self._rows[key][field]
        end = self._strings.index(b"\0", offset)
        return self._strings[offset:end].decode("utf-8", "replace")
