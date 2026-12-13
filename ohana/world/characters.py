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

CREATE TABLE IF NOT EXISTS action_buttons (
    owner   INTEGER NOT NULL,                      -- guid du personnage
    button  INTEGER NOT NULL,                      -- 0-119 (10 barres de 12 boutons)
    packed  INTEGER NOT NULL,                      -- action | (type << 24) : 0 sort, 64 macro, 128 objet
    PRIMARY KEY (owner, button)
);

CREATE TABLE IF NOT EXISTS guild (                -- etape 23
    guildid     INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL UNIQUE COLLATE NOCASE,
    leaderguid  INTEGER NOT NULL,
    motd        TEXT NOT NULL DEFAULT '',
    info        TEXT NOT NULL DEFAULT '',
    createdate  INTEGER NOT NULL,                  -- horodatage unix
    emblem_style INTEGER NOT NULL DEFAULT -1, emblem_color INTEGER NOT NULL DEFAULT -1,
    border_style INTEGER NOT NULL DEFAULT -1, border_color INTEGER NOT NULL DEFAULT -1,
    background_color INTEGER NOT NULL DEFAULT -1
);
CREATE TABLE IF NOT EXISTS guild_rank (
    guildid INTEGER NOT NULL,
    rid     INTEGER NOT NULL,                      -- 0 maitre de guilde, 1 officier... jusqu'a 9
    rname   TEXT NOT NULL,
    rights  INTEGER NOT NULL,
    PRIMARY KEY (guildid, rid)
);
CREATE TABLE IF NOT EXISTS guild_member (
    guildid INTEGER NOT NULL,
    guid    INTEGER NOT NULL PRIMARY KEY,          -- un personnage n'est que dans une guilde
    rank    INTEGER NOT NULL,
    pnote   TEXT NOT NULL DEFAULT '',
    offnote TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS petition (               -- chartes de guilde en cours
    petitionguid INTEGER PRIMARY KEY,              -- numero de l'objet « Charte de guilde »
    ownerguid    INTEGER NOT NULL,
    name         TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS petition_sign (
    petitionguid INTEGER NOT NULL,
    playerguid   INTEGER NOT NULL,
    player_account INTEGER NOT NULL,
    PRIMARY KEY (petitionguid, playerguid)
);

CREATE TABLE IF NOT EXISTS character_spell (
    owner INTEGER NOT NULL,                        -- guid du personnage
    spell INTEGER NOT NULL,                        -- sort appris chez un maitre (en plus des sorts de depart)
    PRIMARY KEY (owner, spell)
);

CREATE TABLE IF NOT EXISTS quest_status (
    owner    INTEGER NOT NULL,                     -- guid du personnage
    quest    INTEGER NOT NULL,
    status   INTEGER NOT NULL DEFAULT 0,           -- 0 aucun, 1 terminee (a rendre), 3 en cours
    rewarded INTEGER NOT NULL DEFAULT 0,           -- deja rendue
    slot     INTEGER NOT NULL DEFAULT -1,          -- place dans le journal (-1 = pas dans le journal)
    c0 INTEGER NOT NULL DEFAULT 0, c1 INTEGER NOT NULL DEFAULT 0,      -- monstres tues par objectif
    c2 INTEGER NOT NULL DEFAULT 0, c3 INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (owner, quest)
);
"""

# Colonnes ajoutees apres coup : la base existante est mise a jour toute seule au demarrage
MIGRATIONS = [
    ("characters", "outfit_given", "INTEGER NOT NULL DEFAULT 0"),
    ("characters", "money", "INTEGER NOT NULL DEFAULT 0"),           # en pieces de cuivre
    ("characters", "actions_init", "INTEGER NOT NULL DEFAULT 0"),    # barre d'action de depart deja posee
    ("characters", "xp", "INTEGER NOT NULL DEFAULT 0"),              # experience dans le niveau actuel
    ("characters", "talent_reset_cost", "INTEGER NOT NULL DEFAULT 0"),  # prix du dernier oubli des talents
    ("characters", "logout_time", "INTEGER NOT NULL DEFAULT 0"),     # pour la liste de guilde (« il y a 3 jours »)
    ("characters", "bank_slots", "INTEGER NOT NULL DEFAULT 0"),      # emplacements de sacs de banque achetes
    ("characters", "instance_id", "INTEGER NOT NULL DEFAULT 0"),     # copie de donjon ou l'on s'est deconnecte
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

    async def query(self, sql: str, args=()) -> list[dict]:
        """Requete libre (guildes, chartes...)."""
        return await asyncio.to_thread(self._run, sql, args)

    async def execute(self, sql: str, args=()) -> int:
        return await asyncio.to_thread(self._run, sql, args, False)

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

    async def save_position(self, guid, map_id, zone, x, y, z, o, instance: int = 0) -> None:
        await asyncio.to_thread(self._run, "UPDATE characters SET map = ?, zone = ?, x = ?, y = ?, z = ?, orientation = ?,"
                                " instance_id = ? WHERE guid = ?", (map_id, zone, x, y, z, o, instance, guid), False)

    async def set_first_login_done(self, guid: int) -> None:
        await asyncio.to_thread(self._run, "UPDATE characters SET first_login = 0 WHERE guid = ?", (guid,), False)

    async def delete(self, guid: int) -> None:
        await asyncio.to_thread(self._run, "DELETE FROM items WHERE owner = ?", (guid,), False)
        await asyncio.to_thread(self._run, "DELETE FROM action_buttons WHERE owner = ?", (guid,), False)
        await asyncio.to_thread(self._run, "DELETE FROM quest_status WHERE owner = ?", (guid,), False)
        await asyncio.to_thread(self._run, "DELETE FROM character_spell WHERE owner = ?", (guid,), False)
        await asyncio.to_thread(self._run, "DELETE FROM petition_sign WHERE playerguid = ?", (guid,), False)
        try:
            await asyncio.to_thread(self._run, "DELETE FROM mail WHERE receiver = ?", (guid,), False)
        except sqlite3.OperationalError:                   # table creee par le courrier (etape 25)
            pass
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

    async def move_items(self, moves: list[tuple[int, int]]) -> None:
        """[(objet, nouvel emplacement)] en une transaction. Pour un echange on passe par un emplacement
        provisoire negatif, sinon la contrainte UNIQUE (owner, slot) refuserait la premiere ecriture."""
        def run():
            with self._lock:
                for i, (low, _slot) in enumerate(moves):
                    self._conn.execute("UPDATE items SET slot = ? WHERE guid = ?", (-1 - i, low))
                for low, slot in moves:
                    self._conn.execute("UPDATE items SET slot = ? WHERE guid = ?", (slot, low))
                self._conn.commit()
        await asyncio.to_thread(run)

    async def delete_item(self, low: int) -> None:
        await asyncio.to_thread(self._run, "DELETE FROM items WHERE guid = ?", (low,), False)

    async def set_level_xp(self, guid: int, level: int, xp: int) -> None:
        await asyncio.to_thread(self._run, "UPDATE characters SET level = ?, xp = ? WHERE guid = ?",
                                (level, xp, guid), False)

    async def set_money(self, guid: int, money: int) -> None:
        await asyncio.to_thread(self._run, "UPDATE characters SET money = ? WHERE guid = ?", (money, guid), False)

    async def give_items(self, owner: int, placed: list[tuple[int, int, int]]) -> None:
        for slot, entry, count in placed:
            await asyncio.to_thread(self._run, "INSERT INTO items (owner, slot, entry, count) VALUES (?, ?, ?, ?)",
                                    (owner, slot, entry, count), False)
        await asyncio.to_thread(self._run, "UPDATE characters SET outfit_given = 1 WHERE guid = ?", (owner,), False)

    # ------------------------------------------------------------------ barre d'action
    async def action_buttons(self, owner: int) -> dict[int, int]:
        rows = await asyncio.to_thread(self._run, "SELECT button, packed FROM action_buttons WHERE owner = ?", (owner,))
        return {r["button"]: r["packed"] for r in rows}

    async def set_action_button(self, owner: int, button: int, packed: int) -> None:
        if packed:
            await asyncio.to_thread(self._run, "INSERT OR REPLACE INTO action_buttons (owner, button, packed)"
                                    " VALUES (?, ?, ?)", (owner, button, packed), False)
        else:
            await asyncio.to_thread(self._run, "DELETE FROM action_buttons WHERE owner = ? AND button = ?",
                                    (owner, button), False)

    async def set_actions_init_done(self, guid: int) -> None:
        await asyncio.to_thread(self._run, "UPDATE characters SET actions_init = 1 WHERE guid = ?", (guid,), False)

    # ------------------------------------------------------------------ quetes
    async def quest_states(self, owner: int) -> list[dict]:
        return await asyncio.to_thread(self._run, "SELECT * FROM quest_status WHERE owner = ?", (owner,))

    async def save_quest_state(self, owner: int, quest: int, status: int, rewarded: int, slot: int,
                               counts: list[int]) -> None:
        await asyncio.to_thread(self._run, "INSERT OR REPLACE INTO quest_status (owner, quest, status, rewarded,"
                                " slot, c0, c1, c2, c3) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                                (owner, quest, status, rewarded, slot, *counts), False)

    # ------------------------------------------------------------------ sorts appris
    async def spells(self, owner: int) -> list[int]:
        rows = await asyncio.to_thread(self._run, "SELECT spell FROM character_spell WHERE owner = ?", (owner,))
        return [r["spell"] for r in rows]

    async def remove_spell(self, owner: int, spell: int) -> None:
        await asyncio.to_thread(self._run, "DELETE FROM character_spell WHERE owner = ? AND spell = ?",
                                (owner, spell), False)

    async def set_talent_reset_cost(self, guid: int, cost: int) -> None:
        await asyncio.to_thread(self._run, "UPDATE characters SET talent_reset_cost = ? WHERE guid = ?",
                                (cost, guid), False)

    async def add_spell(self, owner: int, spell: int) -> None:
        await asyncio.to_thread(self._run, "INSERT OR IGNORE INTO character_spell (owner, spell) VALUES (?, ?)",
                                (owner, spell), False)
