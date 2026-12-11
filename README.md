# ohana-vanilla-py

Un émulateur de serveur **World of Warcraft 1.12.1 (Vanilla)** écrit en Python, pour apprendre
comment fonctionne un serveur comme MaNGOS. Serveur local uniquement, projet d'apprentissage.

- Python 3.11+ (`asyncio`), une seule dépendance : **PyMySQL**
- Réutilise la base de comptes `realmd` de CMaNGOS : les comptes existants fonctionnent tels quels

## Feuille de route

| Étape | Contenu | État |
|---|---|---|
| 1 | Serveur d'authentification : SRP6, liste des royaumes | ✅ |
| 2 | Serveur de monde : chiffrement des en-têtes, écran des personnages, création | à venir |
| 3 | Entrée dans le monde (`SMSG_UPDATE_OBJECT`) | à venir |
| 4 | Déplacements, chat, plusieurs joueurs | à venir |
| 5 | PNJ depuis la base, commandes MJ, téléportation… | à venir |

## Installation

```
pip install -r requirements.txt
copy config.example.toml config.toml
```

Dans `config.toml`, mets l'utilisateur et le mot de passe MariaDB. Ce fichier n'est jamais envoyé sur GitHub.

## Lancer le serveur d'authentification

1. Arrête le `realmd.exe` de CMaNGOS, car les deux utilisent le port 3724.
2. Double-clique `Lancer auth.bat`, ou lance `python -m ohana.auth`.
3. Lance le client 1.12.1 et connecte-toi avec ton compte habituel.

La liste des royaumes vient de la table `realmlist`. Les royaumes TBC et WotLK s'affichent grisés,
parce que ce ne sont pas des royaumes Vanilla.

**Test bonus :** si le `mangosd` Vanilla de CMaNGOS tourne, choisis le royaume Vanilla. Notre serveur
Python enregistre la clé de session exactement comme le realmd de CMaNGOS, donc mangosd t'accepte.
C'est la preuve que notre SRP6 est correct.

## Outils

```
python tools/account.py create NOM MOTDEPASSE [--gm 3]   # crée un compte
python tools/account.py password NOM NOUVEAU             # change le mot de passe
python tools/account.py check NOM MOTDEPASSE             # vérifie un mot de passe
python tests/fake_client.py NOM MOTDEPASSE               # faux client : se connecte sans lancer le jeu
python -m unittest discover tests                        # tests automatiques
```

## Organisation

```
ohana/
  config.py            lecture de config.toml
  shared/
    bytebuf.py         lecture/écriture de paquets binaires (little-endian)
    database.py        accès MariaDB (PyMySQL dans des threads, pour ne pas bloquer asyncio)
    log.py             journal coloré
  auth/
    srp6.py            l'algorithme SRP6, commenté pas à pas
    opcodes.py         codes du protocole d'authentification
    server.py          le serveur (challenge, preuve, liste des royaumes)
    __main__.py        point d'entrée : python -m ohana.auth
tools/account.py       gestion des comptes
tests/                 tests SRP6 + faux client
```

## Notes de cours : le protocole d'authentification

Le client se connecte au port **3724**. Chaque message commence par un octet de commande.

| Commande | Sens | Contenu |
|---|---|---|
| `0x00` LOGON_CHALLENGE | client → serveur | version, build (5875), langue (`frFR`), nom du compte |
| `0x00` LOGON_CHALLENGE | serveur → client | B, g, N, sel s |
| `0x01` LOGON_PROOF | client → serveur | A, M1 (preuve que le client connaît le mot de passe) |
| `0x01` LOGON_PROOF | serveur → client | M2 (preuve du serveur) |
| `0x10` REALM_LIST | client → serveur | rien d'utile (4 octets) |
| `0x10` REALM_LIST | serveur → client | nom, adresse, état et nombre de personnages pour chaque royaume |

**SRP6, en bref.** Le mot de passe ne circule jamais. La base ne stocke que `s` (le sel) et
`v = g^x mod N`, avec `x = SHA1(s | SHA1("COMPTE:MOTDEPASSE"))`. Chaque côté calcule un même secret `S`
à partir de valeurs échangées en clair. Ce secret devient la **clé de session K** (40 octets), qui est
enregistrée dans `account.sessionkey`. À l'étape 2, le serveur de monde s'en servira pour chiffrer
les en-têtes des paquets.

**Les pièges, tous gérés dans `srp6.py` :**
- les grands nombres circulent en little-endian ;
- s, A et B sont hachés sur 32 octets, et K sur 40, même quand le nombre est plus petit ;
- `sessionkey` est enregistré en hexadécimal « à l'envers », sur 80 caractères (format OpenSSL de CMaNGOS).
