"""
Base des personnages (SQLite : un simple fichier data/characters.sqlite, rien a installer).

CMaNGOS utilise une base MariaDB "characters" avec des dizaines de tables ; ici on commence
avec une seule table, et on l'enrichira au fil des etapes (inventaire, sorts, quetes...).
"""
from __future__ import annotations

import asyncio
import sqlite3
import threading
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS characters (
    guid         INTEGER PRIMARY KEY AUTOINCREMENT,
    account      INTEGER NOT NULL,
    name         TEXT    NOT NULL UNIQUE COLLATE NOCASE,
    race         INTEGER NOT NULL,
    class        INTEGER NOT NULL,
    gender       INTEGER NOT NULL,
    skin         INTEGER NOT NULL DEFAULT 0,
    face         INTEGER NOT NULL DEFAULT 0,
    hair_style   INTEGER NOT NULL DEFAULT 0,
    hair_color   INTEGER NOT NULL DEFAULT 0,
    facial_hair  INTEGER NOT NULL DEFAULT 0,
    level        INTEGER NOT NULL DEFAULT 1,
    map          INTEGER NOT NULL,
    zone         INTEGER NOT NULL,
    x            REAL    NOT NULL,
    y            REAL    NOT NULL,
    z            REAL    NOT NULL,
    orientation  REAL    NOT NULL DEFAULT 0,
    first_login  INTEGER NOT NULL DEFAULT 1,
    created_at   TEXT    NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_characters_account ON characters(account);

CREATE TABLE IF NOT EXISTS items (
    guid   INTEGER PRIMARY KEY AUTOINCREMENT,      -- numero de l'objet (son GUID = 0x4000 << 48 | guid)
    owner  INTEGER NOT NULL,                       -- guid du personnage
    slot   INTEGER NOT NULL,                       -- 0-18 equipement, 19-22 sacs, 23-38 sac a dos
    entry  INTEGER NOT NULL,                       -- item_template.entry
    count  INTEGER NOT NULL DEFAULT 1,
    UNIQUE (owner, slot)
);
"""

# Colonnes ajoutees apres coup : la base existante est mise a jour toute seule au demarrage
MIGRATIONS = [
    ("characters", "outfit_given", "INTEGER NOT NULL DEFAULT 0"),
    ("characters", "money", "INTEGER NOT NULL DEFAULT 0"),           # en pieces de cuivre
]


class CharacterDB:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(SCHEMA)
        for table, column, decl in MIGRATIONS:
            cols = [r[1] for r in self._conn.execute("PRAGMA table_info(%s)" % table)]
            if column not in cols:
                self._conn.execute("ALTER TABLE %s ADD COLUMN %s %s" % (table, column, decl))
        self._conn.commit()

    def _run(self, sql, args=(), fetch=True):
        with self._lock:
            cur = self._conn.execute(sql, args)
            if fetch:
                return [dict(r) for r in cur.fetchall()]
            self._conn.commit()
            return cur.lastrowid

    async def list_for_account(self, account: int) -> list[dict]:
        return await asyncio.to_thread(self._run, "SELECT * FROM characters WHERE account = ? ORDER BY guid", (account,))

    async def count_for_account(self, account: int) -> int:
        rows = await asyncio.to_thread(self._run, "SELECT COUNT(*) AS n FROM characters WHERE account = ?", (account,))
        return rows[0]["n"]

    async def name_exists(self, name: str) -> bool:
        rows = await asyncio.to_thread(self._run, "SELECT 1 FROM characters WHERE name = ?", (name,))
        return bool(rows)

    async def get(self, guid: int) -> dict | None:
        rows = await asyncio.to_thread(self._run, "SELECT * FROM characters WHERE guid = ?", (guid,))
        return rows[0] if rows else None

    async def create(self, c: dict) -> int:
        cols = ", ".join(c)
        marks = ", ".join("?" for _ in c)
        return await asyncio.to_thread(self._run, f"INSERT INTO characters ({cols}) VALUES ({marks})",
                                       tuple(c.values()), False)

    async def save_position(self, guid, map_id, zone, x, y, z, o) -> None:
        await asyncio.to_thread(self._run, "UPDATE characters SET map = ?, zone = ?, x = ?, y = ?, z = ?, orientation = ?"
                                " WHERE guid = ?", (map_id, zone, x, y, z, o, guid), False)

    async def set_first_login_done(self, guid: int) -> None:
        await asyncio.to_thread(self._run, "UPDATE characters SET first_login = 0 WHERE guid = ?", (guid,), False)

    async def delete(self, guid: int) -> None:
        await asyncio.to_thread(self._run, "DELETE FROM items WHERE owner = ?", (guid,), False)
        await asyncio.to_thread(self._run, "DELETE FROM characters WHERE guid = ?", (guid,), False)

    # ------------------------------------------------------------------ objets
    async def items(self, owner: int) -> list[dict]:
        return await asyncio.to_thread(self._run, "SELECT * FROM items WHERE owner = ? ORDER BY slot", (owner,))

    async def equipped_items(self, owners: list[int]) -> list[dict]:
        if not owners:
            return []
        marks = ", ".join("?" for _ in owners)
        return await asyncio.to_thread(self._run, "SELECT * FROM items WHERE slot < 20 AND owner IN (%s)" % marks,
                                       tuple(owners))

    async def insert_item(self, owner: int, slot: int, entry: int, count: int) -> int:
        return await asyncio.to_thread(self._run, "INSERT INTO items (owner, slot, entry, count) VALUES (?, ?, ?, ?)",
                                       (owner, slot, entry, count), False)

    async def set_item_count(self, low: int, count: int) -> None:
        await asyncio.to_thread(self._run, "UPDATE items SET count = ? WHERE guid = ?", (count, low), False)

    async def delete_item(self, low: int) -> None:
        await asyncio.to_thread(self._run, "DELETE FROM items WHERE guid = ?", (low,), False)

    async def set_money(self, guid: int, money: int) -> None:
        await asyncio.to_thread(self._run, "UPDATE characters SET money = ? WHERE guid = ?", (money, guid), False)

    async def give_items(self, owner: int, placed: list[tuple[int, int, int]]) -> None:
        for slot, entry, count in placed:
            await asyncio.to_thread(self._run, "INSERT INTO items (owner, slot, entry, count) VALUES (?, ?, ?, ?)",
                                    (owner, slot, entry, count), False)
        await asyncio.to_thread(self._run, "UPDATE characters SET outfit_given = 1 WHERE guid = ?", (owner,), False)
