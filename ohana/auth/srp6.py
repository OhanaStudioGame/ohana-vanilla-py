"""
SRP6 tel que l'utilise le client WoW 1.12.1 (et CMaNGOS).

SRP6 permet de verifier un mot de passe SANS qu'il circule sur le reseau,
et sans que le serveur le connaisse : la base ne stocke que
  s = le sel (salt), un nombre aleatoire
  v = le verificateur, v = g^x mod N  avec  x = SHA1(s | SHA1("COMPTE:MOTDEPASSE"))

Deroulement d'une connexion :
  1. client -> serveur : le nom du compte
  2. serveur -> client : B (cle publique ephemere du serveur), g, N, s
  3. client -> serveur : A (cle publique ephemere du client) et M1 (preuve du client)
  4. le serveur calcule de son cote la meme cle secrete S, puis M ;
     si M == M1 le mot de passe est bon et il renvoie M2 (sa propre preuve).
  5. Les deux cotes partagent maintenant une cle de session K (40 octets),
     qui servira au serveur de monde (etape 2) pour chiffrer les en-tetes des paquets.

Piege n°1 : TOUS les grands nombres circulent en little-endian (octet de poids faible d'abord).
Piege n°2 : le client hache s, A et B sur 32 octets et K sur 40, meme si le nombre est plus petit.
"""
from __future__ import annotations

import hashlib
import os

# Constantes du protocole (identiques dans tous les serveurs WoW)
N = int("894B645E89E1535BBDAD5B8B290650530801B18EBFBF5E8FAB3C82872A3E9BB7", 16)
G = 7
K_MULT = 3  # le "k" de SRP6 (fixe a 3 pour WoW)


# ----------------------------------------------------------------------------- outils
def sha1(*parts: bytes) -> bytes:
    h = hashlib.sha1()
    for p in parts:
        h.update(p)
    return h.digest()


def to_le(n: int, size: int = 0) -> bytes:
    """Entier -> octets little-endian, sur au moins `size` octets (comme BigNumber::AsByteArray)."""
    length = max(size, (n.bit_length() + 7) // 8, 1)
    return n.to_bytes(length, "little")


def from_le(b: bytes) -> int:
    return int.from_bytes(b, "little")


def interleave_session_key(S: int) -> bytes:
    """Transforme S en cle de session K de 40 octets (meme algorithme que le client).

    S est pris sur 32 octets little-endian, sans ses octets nuls de tete (et un de plus
    si la longueur restante est impaire). Les octets pairs et impairs sont haches
    separement, puis les deux SHA1 sont entrelaces.
    """
    t = to_le(S, 32)
    skip = 0
    while skip < len(t) and t[skip] == 0:
        skip += 1
    if (len(t) - skip) % 2:
        skip += 1
    half = (len(t) - skip) // 2
    even = bytes(t[skip + i * 2] for i in range(half))
    odd = bytes(t[skip + i * 2 + 1] for i in range(half))
    h_even, h_odd = sha1(even), sha1(odd)
    k = bytearray(40)
    for i in range(20):
        k[i * 2] = h_even[i]
        k[i * 2 + 1] = h_odd[i]
    return bytes(k)


# ----------------------------------------------------------------------------- comptes
def make_verifier(username: str, password: str, salt: int | None = None) -> tuple[int, int]:
    """Calcule (s, v) pour un compte, comme CMaNGOS a la creation d'un compte."""
    if salt is None:
        # sel de 32 octets dont l'octet de poids fort est non nul (le client le hache toujours sur 32 octets)
        while True:
            salt = from_le(os.urandom(32))
            if salt.bit_length() > 248:
                break
    identity = sha1(f"{username.upper()}:{password.upper()}".encode("utf-8"))
    x = from_le(sha1(to_le(salt), identity))
    return salt, pow(G, x, N)


def to_db_hex(n: int) -> str:
    """Format des colonnes v et s de la table account (BN_bn2hex : big-endian, majuscules)."""
    return format(n, "X")


def session_key_db_hex(k: bytes) -> str:
    """Format de la colonne sessionkey : K vu comme un nombre little-endian, ecrit en hexa
    big-endian sur 80 caracteres (c'est ce que relit mangosd)."""
    return k[::-1].hex().upper()


# ----------------------------------------------------------------------------- cote serveur
class ServerSRP6:
    """Etat SRP6 d'une connexion cote serveur."""

    def __init__(self, username: str, v: int, s: int):
        self.username = username.upper()
        self.v = v
        self.s = s
        self.b = from_le(os.urandom(19))          # secret ephemere du serveur (19 octets comme CMaNGOS)
        self.B = (K_MULT * v + pow(G, self.b, N)) % N
        self.A = 0
        self.K = b""
        self.M = b""

    def verify_client(self, A_bytes: bytes, M1: bytes) -> bool:
        """Calcule K et M a partir de A ; renvoie True si la preuve du client (M1) est correcte."""
        A = from_le(A_bytes)
        if A % N == 0:                             # protection SRP : A ne doit jamais valoir 0 mod N
            return False
        self.A = A
        u = from_le(sha1(to_le(A, 32), to_le(self.B, 32)))
        S = pow(A * pow(self.v, u, N), self.b, N)
        self.K = interleave_session_key(S)

        hash_n = sha1(to_le(N))
        hash_g = sha1(to_le(G))
        n_xor_g = bytes(a ^ b for a, b in zip(hash_n, hash_g))
        self.M = sha1(n_xor_g, sha1(self.username.encode("utf-8")),
                      to_le(self.s, 32), to_le(A, 32), to_le(self.B, 32), self.K)
        return self.M == M1

    def server_proof(self) -> bytes:
        """M2 = SHA1(A | M | K) : prouve au client que le serveur connait aussi la cle."""
        return sha1(to_le(self.A, 32), self.M, self.K)


# ----------------------------------------------------------------------------- cote client (tests)
class ClientSRP6:
    """Ce que fait WoW.exe ; sert uniquement aux tests automatiques."""

    def __init__(self, username: str, password: str):
        self.username = username.upper()
        self.password = password.upper()
        self.a = from_le(os.urandom(19))
        self.A = pow(G, self.a, N)

    def process_challenge(self, B_bytes: bytes, s_bytes: bytes) -> tuple[bytes, bytes]:
        B, s = from_le(B_bytes), from_le(s_bytes)
        identity = sha1(f"{self.username}:{self.password}".encode())
        x = from_le(sha1(s_bytes, identity))
        u = from_le(sha1(to_le(self.A, 32), to_le(B, 32)))
        S = pow((B - K_MULT * pow(G, x, N)) % N, self.a + u * x, N)
        self.K = interleave_session_key(S)
        n_xor_g = bytes(a ^ b for a, b in zip(sha1(to_le(N)), sha1(to_le(G))))
        self.M1 = sha1(n_xor_g, sha1(self.username.encode()), to_le(s, 32),
                       to_le(self.A, 32), to_le(B, 32), self.K)
        return to_le(self.A, 32), self.M1

    def expected_server_proof(self) -> bytes:
        return sha1(to_le(self.A, 32), self.M1, self.K)
