# ohana-vanilla-py

Un émulateur de serveur **World of Warcraft 1.12.1 (Vanilla)** écrit en Python, pour apprendre
comment fonctionne un serveur comme MaNGOS. Serveur local uniquement, projet d'apprentissage.

- Python 3.11+ (`asyncio`), une seule dépendance : **PyMySQL**
- Réutilise la base de comptes `realmd` de CMaNGOS : les comptes existants fonctionnent tels quels

## Feuille de route

| Étape | Contenu | État |
|---|---|---|
| 1 | Serveur d'authentification : SRP6, liste des royaumes | ✅ |
| 2 | Serveur de monde : chiffrement des en-têtes, écran des personnages, création | ✅ |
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

## Lancer le serveur de monde

1. Lance `Lancer world.bat`, ou `python -m ohana.world`. Le serveur ajoute lui-même le royaume
   **« Ohana Python »** (id 4, port 8095) dans `realmlist`, et le marque hors ligne quand on l'arrête.
2. Dans le jeu, choisis ce royaume. Tu peux créer, afficher et supprimer des personnages.

Les personnages sont enregistrés dans `data/characters.sqlite`, un simple fichier SQLite.
Les points de départ sont lus dans la base du monde de CMaNGOS (`classicmangos.playercreateinfo`).
Le bouton « Entrer dans le monde » sera traité à l'étape 3.

## Outils

```
python tools/account.py create NOM MOTDEPASSE [--gm 3]   # crée un compte
python tools/account.py password NOM NOUVEAU             # change le mot de passe
python tools/account.py check NOM MOTDEPASSE             # vérifie un mot de passe
python tests/fake_client.py NOM MOTDEPASSE               # faux client : se connecte sans lancer le jeu
python tests/fake_world_client.py NOM MOTDEPASSE         # faux client : authentification + monde + liste des personnages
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
  world/
    opcodes.py         les 827 opcodes du client 1.12 (générés depuis CMaNGOS)
    crypt.py           chiffrement des en-têtes de paquets
    addons.py          réponse à la liste des addons (SMSG_ADDON_INFO)
    characters.py      base des personnages (SQLite)
    session.py         une connexion : poignée de main, écran des personnages
    server.py          le serveur, son inscription dans realmlist
    __main__.py        point d'entrée : python -m ohana.world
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

## Notes de cours : le serveur de monde

**Format d'un paquet.**
- Du client vers le serveur : `[taille : 2 octets big-endian][opcode : 4 octets][contenu]`.
- Du serveur vers le client : `[taille : 2 octets big-endian][opcode : 2 octets][contenu]`.

La taille compte l'opcode et le contenu. C'est le seul endroit du protocole en big-endian.

**Poignée de main.**
1. Le serveur envoie `SMSG_AUTH_CHALLENGE`, une graine aléatoire de 4 octets, en clair.
2. Le client répond `CMSG_AUTH_SESSION` avec son build, son compte, sa propre graine et
   `SHA1(compte | 0 | graine client | graine serveur | K)`, suivis de la liste de ses addons compressée avec zlib.
3. Le serveur relit K dans `account.sessionkey` (là où l'étape 1 l'a enregistrée), refait le SHA1
   et compare. S'ils sont identiques, le client prouve qu'il vient bien de s'authentifier, sans jamais renvoyer K.
4. À partir de là, **seuls les en-têtes sont chiffrés** : 6 octets dans le sens client → serveur,
   4 dans l'autre. Le contenu des paquets reste en clair (voir `crypt.py`).

**Écran des personnages.**
| Paquet | Contenu |
|---|---|
| `CMSG_CHAR_ENUM` → `SMSG_CHAR_ENUM` | pour chaque personnage : guid, nom, race, classe, apparence, niveau, position, 20 emplacements d'équipement visibles |
| `CMSG_CHAR_CREATE` → `SMSG_CHAR_CREATE` | nom, race, classe, sexe, apparence → un code (`0x2E` = succès, `0x31` = nom déjà pris…) |
| `CMSG_CHAR_DELETE` → `SMSG_CHAR_DELETE` | guid → `0x39` = succès |
| `CMSG_PING` → `SMSG_PONG` | toutes les 30 secondes, pour la latence |

Petite astuce : à la première connexion, le niveau est envoyé à 0. C'est ce qui déclenche la cinématique d'introduction de la race.
