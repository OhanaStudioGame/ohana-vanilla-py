"""
Acces MariaDB / MySQL.

PyMySQL est "bloquant" : pour ne pas geler la boucle asyncio pendant une requete,
chaque appel est execute dans un thread (asyncio.to_thread). Un verrou garantit
qu'une seule requete utilise la connexion a la fois.
"""
from __future__ import annotations

import asyncio
import logging
import threading

import pymysql
import pymysql.cursors

log = logging.getLogger("db")


class Database:
    def __init__(self, host: str, port: int, user: str, password: str, name: str):
        self.params = dict(host=host, port=int(port), user=user, password=password, database=name,
                           charset="utf8mb4", autocommit=True, cursorclass=pymysql.cursors.DictCursor,
                           connect_timeout=5)
        self.name = name
        self._conn = None
        self._lock = threading.Lock()

    def _connection(self):
        if self._conn is None:
            self._conn = pymysql.connect(**self.params)
        else:
            self._conn.ping(reconnect=True)  # reconnecte si MariaDB a coupe la connexion
        return self._conn

    def _run(self, sql: str, args, fetch: bool):
        with self._lock:
            with self._connection().cursor() as cur:
                cur.execute(sql, args)
                # fetchall() renvoie un tuple vide () quand il n'y a aucune ligne : on force une vraie liste
                return list(cur.fetchall()) if fetch else cur.rowcount

    async def query(self, sql: str, args=None) -> list[dict]:
        """SELECT -> liste de dictionnaires. Toujours passer les valeurs via args (%s), jamais par concatenation."""
        return await asyncio.to_thread(self._run, sql, args, True)

    async def query_one(self, sql: str, args=None) -> dict | None:
        rows = await self.query(sql, args)
        return rows[0] if rows else None

    async def execute(self, sql: str, args=None) -> int:
        return await asyncio.to_thread(self._run, sql, args, False)

    def check(self) -> None:
        """Test de connexion au demarrage (synchrone)."""
        with self._lock:
            self._connection()
        log.info("Connecte a la base %s (%s:%s)", self.name, self.params["host"], self.params["port"])
