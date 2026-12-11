"""Codes du protocole d'authentification (port 3724)."""
from enum import IntEnum


class AuthCmd(IntEnum):
    LOGON_CHALLENGE = 0x00
    LOGON_PROOF = 0x01
    RECONNECT_CHALLENGE = 0x02
    RECONNECT_PROOF = 0x03
    REALM_LIST = 0x10


class AuthResult(IntEnum):
    SUCCESS = 0x00
    FAILED_BANNED = 0x03
    FAILED_UNKNOWN_ACCOUNT = 0x04        # le client affiche "informations invalides"
    FAILED_INCORRECT_PASSWORD = 0x05
    FAILED_ALREADY_ONLINE = 0x06
    FAILED_DB_BUSY = 0x08
    FAILED_VERSION_INVALID = 0x09
    FAILED_SUSPENDED = 0x0C
    FAILED_NOACCESS = 0x0D


class RealmFlags(IntEnum):
    NONE = 0x00
    INVALID = 0x01
    OFFLINE = 0x02           # mis a jour par mangosd au demarrage / a l'arret
    SPECIFY_BUILD = 0x04
    NEW_PLAYERS = 0x20
    RECOMMENDED = 0x40


# Builds 1.12.x acceptes (1.12.1 = 5875)
SUPPORTED_BUILDS = {5875: "1.12.1", 6005: "1.12.2", 6141: "1.12.3"}

# "VersionChallenge" : 16 octets envoyes avec le challenge, toujours les memes
VERSION_CHALLENGE = bytes([0xBA, 0xA3, 0x1E, 0x99, 0xA0, 0x0B, 0x21, 0x57,
                           0xFC, 0x37, 0x3F, 0xB3, 0x69, 0xCD, 0xD2, 0xF1])

# Categorie (onglet de la liste des royaumes) d'apres la colonne realmlist.timezone, pour les clients 1.x
CLASSIC_REALM_CATEGORY = [0, 1, 1, 5, 1, 1, 1, 1, 1, 2, 3, 5, 1, 1, 1, 1, 1, 1, 1, 2,
                          1, 1, 1, 3, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1]
