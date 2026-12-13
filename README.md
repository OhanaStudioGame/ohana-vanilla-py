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
| 3 | Entrée dans le monde (`SMSG_UPDATE_OBJECT`) | ✅ |
| 4 | Déplacements, chat, plusieurs joueurs | ✅ |
| 5 | Peupler le monde : les PNJ de la base `classicmangos` | ✅ |
| 6 | Équipement de départ : objets, inventaire, fiches d'objets | ✅ |
| 7 | Dialogues, textes des PNJ, vendeurs (achat, vente), argent | ✅ |
| 8 | Compétences, maîtrises d'armes et d'armures, barre d'action sauvegardée | ✅ |
| 9 | Gérer l'inventaire : équiper, déplacer, empiler, séparer, détruire | ✅ |
| 10 | Combat au corps à corps : attaque automatique, poursuite, mort, expérience, niveaux | ✅ |
| 11 | Butin : argent et objets tirés dans les tables de CMaNGOS | ✅ |
| 12 | Monstres agressifs : factions hostiles et rayon d'aggro | ✅ |
| 13 | Quêtes : « ! » et « ? », accepter, tuer, ramasser, rendre, chaînes de quêtes | ✅ |
| 14 | Sacs : 4 emplacements, ranger, déplacer, sacs spéciaux (carquois…) | ✅ |
| 15 | Sorts : incantation, coût, recharge, dégâts, soins, auras, points de combo | ✅ |
| 16 | Maîtres de classe : apprendre sorts et rangs, conditions des dialogues | ✅ |
| 17 | Talents : points, arbres, rangs, oubli chez le maître | ✅ |
| 18 | Montures : compétence Monte, brides, vitesse, descendre de monture | ✅ |
| 19 | Groupes : invitations, liste, chef, cadres de groupe, chat, XP partagée, butin | ✅ |
| 20 | GameObjects : portes, coffres, chaises, plantes et filons, panneaux, objets de quête | ✅ |
| 21 | Butin de groupe : jets de dés (besoin, cupidité), besoin avant cupidité, maître du butin | ✅ |
| 22 | Échanges entre joueurs : objets, argent, double acceptation | ✅ |
| 23 | Guildes : charte et signatures, rangs et droits, chat /guilde et /officier, liste, tabard | ✅ |
| 24 | Raids : 40 joueurs, sous-groupes, assistants, /raid et /rw, appel, marqueurs, /roll | ✅ |
| 25 | Courrier : envoyer, recevoir, objets, argent, contre-remboursement, renvoi, copie | ✅ |
| 26 | Hôtel des ventes : vendre, chercher, enchérir, achat immédiat, annuler, courrier | ✅ |
| 27 | Banque : 24 cases, sacs de banque à acheter, rangement automatique | ✅ |
| 28 | Instances de donjons : téléportation lointaine, portes de donjon, une copie par groupe, réinitialisation | ✅ |
| 29 | JcJ : duels : demande, compte à rebours, combat joueur contre joueur, victoire, abandon, fuite | ✅ |
| 30 | JcJ : champs de bataille : file d'attente, Goulet des Warsong (drapeaux, scores, gardien des esprits, marques d'honneur) | ✅ |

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
« Entrer dans le jeu » fait apparaître ton personnage à son point de départ, avec ses sorts et sa barre
d'action de départ. La cinématique de la race se lance à la première connexion. La position est
sauvegardée quand tu quittes le jeu.

**À plusieurs :** lance deux clients avec deux comptes (`python tools/account.py create NOM MOTDEPASSE`).
Les joueurs à moins de 100 mètres se voient bouger, s'asseoir et discuter. Commandes en jeu : `.aide`, `.gps`, `.qui`, `.argent <pièces d'or>`, `.competences`, `.niveau <n>`.

Le serveur lit aussi les DBC extraits par CMaNGOS (`dbc_path` dans `config.toml`) pour les races,
les classes et les modèles 3D.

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
    dbc.py             lecteur de fichiers DBC (les tables du client)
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
    gamedata.py        races, classes et modèles lus dans les DBC
    update_fields.py   numéros des champs de mise à jour (vie, niveau, modèle…)
    update.py          construction de SMSG_UPDATE_OBJECT
    player.py          les champs d'un joueur
    world.py           le monde partagé : qui est en jeu, qui voit qui
    chat.py            /dire, /crier, /e, /chuchoter et les commandes (.aide, .gps, .qui)
    creatures.py       les PNJ : grille spatiale, modèles, noms traduits
    items.py           les objets : équipement de départ, champs, fiches d'objets
    inventory.py       l'inventaire en jeu : ajouter, empiler, retirer, argent
    gossip.py          dialogues, textes des PNJ, vendeurs
    spells.py          sorts de départ, compétences, maîtrises, barre d'action
    equipment.py       gérer l'inventaire : équiper, déplacer, séparer, détruire
    combat.py          combat au corps à corps, poursuite, mort, expérience, niveaux
    loot.py            le butin : tirage, fenêtre de butin, ramassage
    quests.py          les quêtes : symboles, journal, objectifs, récompenses
    casting.py         lancer des sorts : incantation, effets, auras, points de combo, objets à utiliser
    trainers.py        les maîtres : liste, apprendre un sort, rangs, nouvelles compétences
    conditions.py      les conditions de la base (classe, niveau, quête…)
    talents.py         les talents : apprendre, points libres, oubli chez le maître
    mounts.py          les montures : aura, vitesse, quand on descend
    groups.py          groupes et raids : invitations, chef, sous-groupes, appel, marqueurs
    gameobjects.py     les objets du décor : coffres, portes, boîtes aux lettres, objets de quête
    group_loot.py      le butin de groupe : chacun son tour, jets de dés Besoin / Cupidité
    trade.py           les échanges entre joueurs
    guilds.py          les guildes : charte, rangs, message du jour, tabard
    mail.py            le courrier : lettres, argent, objets, contre-remboursement
    auction.py         l'hôtel des ventes : vendre, enchérir, achat immédiat
    bank.py            la banque : cases, sacs de banque, rangement automatique
    instances.py       les donjons : portes, copies par groupe, réinitialisation
    duel.py            les duels : drapeau, compte à rebours, qui peut frapper qui, fin du duel
    battleground.py    les champs de bataille : file d'attente, parties, Goulet des Warsong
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

## Notes de cours : entrer dans le monde

Après `CMSG_PLAYER_LOGIN`, le serveur envoie une série de paquets, dans cet ordre (voir `handle_player_login`) :

| Paquet | Rôle |
|---|---|
| `SMSG_LOGIN_VERIFY_WORLD` | carte et position : le client affiche l'écran de chargement |
| `SMSG_ACCOUNT_DATA_TIMES` | empreintes des données de compte (macros, options) |
| `SMSG_BINDPOINTUPDATE` | point de retour de la pierre de foyer |
| `SMSG_INITIAL_SPELLS` / `SMSG_ACTION_BUTTONS` | livre de sorts et barre d'action |
| `SMSG_INITIALIZE_FACTIONS` | réputations |
| `SMSG_LOGIN_SETTIMESPEED` | date, heure et vitesse du temps |
| **`SMSG_UPDATE_OBJECT`** | **le joueur lui-même** : l'écran de chargement disparaît |
| `SMSG_TRIGGER_CINEMATIC` | cinématique de la race (première connexion) |

**Les champs de mise à jour.** Pour le client, tout objet du jeu est un tableau d'entiers de 32 bits :
un joueur 1.12 en a 1282. La vie est le champ 22, le niveau le 34, le modèle 3D le 131… Plutôt que
de tout envoyer, `SMSG_UPDATE_OBJECT` contient un **masque de 41 × 32 bits** qui indique quels champs
suivent. Un joueur de niveau 1 n'en a qu'une trentaine de non nuls. C'est le même mécanisme
pour les PNJ, les objets et les coffres, et pour chaque changement (dégâts, gain de niveau…).

**Le GUID compacté.** Un GUID fait 8 octets, souvent presque tous nuls. On envoie un octet-masque
suivi des seuls octets non nuls : le GUID 1 tient en 2 octets au lieu de 8.

**Les DBC.** Ce sont les tables du client (`ChrRaces.dbc`, `CreatureDisplayInfo.dbc`…). Le format
est simple : un en-tête de 20 octets, des enregistrements de taille fixe et un bloc de chaînes (voir `dbc.py`).

## Notes de cours : le multijoueur

**La visibilité.** Chaque session garde la liste des joueurs qu'elle « voit », c'est-à-dire ceux de la même carte
à moins de 100 mètres (`visibility_distance`). Quand deux joueurs se rapprochent, chacun reçoit le
`SMSG_UPDATE_OBJECT` de l'autre, cette fois sans `UPDATEFLAG_SELF` et sans ses champs privés. Quand ils
s'éloignent, chacun reçoit `SMSG_DESTROY_OBJECT`. CMaNGOS découpe le monde en cellules pour aller vite ;
ici on compare toutes les distances, ce qui suffit pour quelques joueurs.

**Le relais des déplacements.** Le client envoie `MSG_MOVE_START_FORWARD`, `MSG_MOVE_JUMP`,
`MSG_MOVE_HEARTBEAT` (toutes les 500 ms en mouvement)… Le serveur met à jour la position et renvoie
**le même paquet** aux joueurs qui te voient, précédé de ton GUID compacté. C'est le client de chaque
joueur qui anime ton personnage entre deux paquets.

**Les mises à jour de valeurs.** Quand tu t'assieds, un seul champ change : l'octet 0 de
`UNIT_FIELD_BYTES_1`. Le serveur envoie un bloc `UPDATETYPE_VALUES` avec un masque qui ne contient
que ce champ. Le même mécanisme servira pour la vie en combat, l'expérience, le niveau…

**La discussion.** `SMSG_MESSAGECHAT` porte la langue. Un Orc qui parle orcien apparaît en
charabia chez un Humain : c'est le client qui brouille le texte, pas le serveur.

## Notes de cours : peupler le monde

**Trois tables.** `creature` dit **où** (une ligne par apparition : modèle, carte, position),
`creature_template` dit **quoi** (nom, niveaux, faction, apparences, drapeaux de PNJ…), et
`creature_addon` / `creature_template_addon` ajoutent les extras : monture, animation permanente, arme rangée.

**La grille spatiale.** Au démarrage, toutes les apparitions sont rangées dans des cases de 100 × 100 mètres.
Pour trouver les créatures proches d'un joueur, on ne regarde que les 9 cases autour de lui au lieu
de parcourir des dizaines de milliers de lignes. C'est le principe des « grids » de CMaNGOS.

**Le GUID d'une créature.** `0xF130 << 48 | entrée << 24 | numéro d'apparition`. Le client peut en déduire
le modèle de la créature (l'entrée) sans rien demander.

**Plusieurs objets par paquet.** Un `SMSG_UPDATE_OBJECT` peut contenir des dizaines de blocs.
Ceux qui sortent du champ de vision sont regroupés dans un bloc `OUT_OF_RANGE_OBJECTS` (type 4) en tête.

**Le nom d'un PNJ n'est jamais dans `SMSG_UPDATE_OBJECT`.** Le client le demande avec `CMSG_CREATURE_QUERY`,
puis le garde dans son cache `WDB/creaturecache.wdb`. Le serveur répond dans la langue du compte
(`account.locale = frFR` → `locales_creature.name_loc2`). C'est pour ça qu'il faut vider le cache WDB
quand on change les traductions.

**Ce qui est laissé de côté** : les PNJ d'événements (`game_event_creature`), les apparitions tirées
au sort (`pool_creature`), les armes en main, les déplacements et les dialogues. Ce seront les prochaines étapes.

## Notes de cours : les objets

**D'où vient l'équipement de départ.** `CharStartOutfit.dbc` contient une ligne par combinaison race/classe/sexe,
avec jusqu'à 12 objets. La table `playercreateinfo_item` de CMaNGOS en ajoute quelques-uns. Chaque objet est
équipé s'il le peut, sinon il est rangé dans le sac à dos. Comme dans CMaNGOS, la nourriture est donnée
par 4 et la boisson par 2.

**Piège du DBC.** Dans `CharStartOutfit.dbc`, la race, la classe, le sexe et la tenue sont 4 champs d'**un octet**.
L'en-tête annonce donc 41 champs pour des enregistrements de 152 octets. Le lecteur découpe désormais
selon la taille réelle (voir `dbc.py`).

**Un objet est un objet du jeu.** Chaque objet a son GUID (`0x4000 << 48 | numéro`) et ses champs
(propriétaire, quantité, durabilité, charges, « lié »). Le client en reçoit un bloc de création
`TYPEID_ITEM` dans `SMSG_UPDATE_OBJECT`, dans l'ordre de CMaNGOS : objets équipés, le joueur, puis le reste.

**Ce que garde le joueur.** Pour chaque emplacement (0 à 38), le GUID de l'objet qui s'y trouve
(`PLAYER_FIELD_INV_SLOT_HEAD`, champs privés). Pour les emplacements équipés, le numéro du modèle de l'objet
(`PLAYER_VISIBLE_ITEM_x_0`, champs publics). C'est ce second champ qui permet aux **autres joueurs**
de dessiner ta tenue sans connaître tes objets.

**La fiche d'objet.** Le nom, l'icône, les statistiques et le texte de l'infobulle ne sont jamais dans
`SMSG_UPDATE_OBJECT`. Le client les demande avec `CMSG_ITEM_QUERY_SINGLE` et les garde dans
`WDB/itemcache.wdb`. On répond en français grâce à `locales_item`.

**La migration de la base.** La colonne `outfit_given` a été ajoutée après coup. Au démarrage, `characters.py`
regarde les colonnes existantes (`PRAGMA table_info`) et ajoute celles qui manquent. Les personnages déjà
créés reçoivent leur équipement à leur prochaine connexion.

## Notes de cours : dialogues et vendeurs

**Le clic droit.** Sur un PNJ qui a le drapeau « dialogue », le client envoie `CMSG_GOSSIP_HELLO`. Le serveur répond
`SMSG_GOSSIP_MESSAGE` : un **numéro de texte** et la **liste des choix**. Le texte n'est pas dans ce paquet :
le client le demande ensuite avec `CMSG_NPC_TEXT_QUERY`, comme pour les noms de PNJ.

**Les tables.** `creature_template.GossipMenuId` → `gossip_menu` (le texte) + `gossip_menu_option` (les choix).
Les choix du menu **0** sont les choix par défaut de tous les PNJ (« Je voudrais regarder vos articles », etc.).
Chaque choix a un type (`option_id` : 1 dialogue, 3 vendeur, 5 maître de classe…) et n'apparaît que si le PNJ
a le drapeau correspondant (`npc_option_npcflag`). On ignore encore les conditions (`condition_id`) : les choix
qui en ont une sont cachés.

**Deux sources de textes.** CMaNGOS range les textes soit dans `npc_text` (traductions dans `locales_npc_text`),
soit dans `npc_text_broadcast_text` → `broadcast_text` (traductions dans `broadcast_text_locale`).
Le serveur regarde les deux.

**Le commerce.**
- `CMSG_LIST_INVENTORY` → `SMSG_LIST_INVENTORY` : les articles de `npc_vendor` et `npc_vendor_template`.
- `CMSG_BUY_ITEM` : prix = `BuyPrice` × lots, quantité = `BuyCount` × lots. On remplit d'abord les piles existantes,
  puis on ouvre de nouvelles cases. Le serveur répond `SMSG_BUY_ITEM`, puis `SMSG_ITEM_PUSH_RESULT`
  (le message « Vous recevez : … »).
- `CMSG_SELL_ITEM` : l'objet est détruit (`SMSG_DESTROY_OBJECT`) et l'argent ajouté (`SellPrice` × quantité).

**L'argent** est un simple champ du joueur, `PLAYER_FIELD_COINAGE`, en pièces de cuivre (1 po = 100 pa = 10 000 pc).
Chaque changement part dans un bloc de valeurs. Le personnage démarre à 0, comme chez Blizzard : `.argent 5`
donne 5 pièces d'or pour tester.

**Pas encore géré** : le rachat (buyback), les stocks limités, les remises de réputation, la réparation, les quêtes,
les maîtres de classe et l'aubergiste.

## Notes de cours : sorts, compétences et maîtrises

Trois notions que le client range chacune à sa place :

| Quoi | Où dans la base CMaNGOS | Comment le client le reçoit |
|---|---|---|
| **Sorts connus** (livre de sorts) | `playercreateinfo_spell` | paquet `SMSG_INITIAL_SPELLS` à la connexion |
| **Compétences** (Dagues 1/5, Langue : commun 300/300…) | `playercreateinfo_skills` + `SkillLine.dbc` | **des champs du joueur** : `PLAYER_SKILL_INFO_1_1` |
| **Maîtrises** (ce qu'on peut équiper) | sorts passifs à effet 60 dans `Spell.dbc` | paquet `SMSG_SET_PROFICIENCY` |

**Les compétences sont des champs.** 128 emplacements de 3 champs : `id | palier << 16`, `valeur | max << 16`,
bonus. La plage dépend de la catégorie de la compétence dans `SkillLine.dbc` : une langue vaut 300/300,
une arme 1/(niveau × 5), une spécialisation de classe a son maximum tout de suite… (`GetSkillRangeType` de CMaNGOS).
Le client s'en sert pour les **langues** : sans « Langue : commun », un humain lisait le texte d'Argus en charabia.

**Les maîtrises viennent des sorts.** « Dagues » (1180), « Cuir » (9077), « Tissu » (9078) sont des sorts passifs
dont un effet vaut 60 (*maîtrise*). Leur colonne `EquippedItemClass` (2 arme, 4 armure) et leur masque de
sous-classes (dague = bit 15, cuir = bit 2…) donnent ce que le personnage peut porter.
Le serveur les additionne et envoie deux `SMSG_SET_PROFICIENCY`. Sans elles, tout est rouge chez les marchands.
Un voleur humain débutant ne sait manier que les dagues et les armes de jet : les épées s'apprennent chez le maître.

**Spell.dbc fait 16 Mo** (22 357 sorts × 173 champs). Le lecteur DBC ne décode plus tout au démarrage :
il note où commence chaque ligne et la décode la première fois qu'on la demande.

**La barre d'action** est sauvegardée (table `action_buttons`) : `CMSG_SET_ACTION_BUTTON` envoie le numéro du bouton
et `action | type << 24` (0 sort, 64 macro, 128 objet), ou 0 pour vider le bouton.

**Lancer un sort** envoie `CMSG_CAST_SPELL` : voir l'étape 15.

## Notes de cours : gérer l'inventaire

**Tout passe par des numéros d'emplacement.** Le sac à dos et l'équipement sont dans le « sac » 255 (le joueur
lui-même) : 0-18 équipement, 19-22 sacs, 23-38 sac à dos. Les paquets du client ne parlent que de ça :

| Geste dans le jeu | Paquet |
|---|---|
| glisser-déposer | `CMSG_SWAP_INV_ITEM` (source, cible) ou `CMSG_SWAP_ITEM` (sac + emplacement des deux côtés) |
| clic droit sur un objet du sac | `CMSG_AUTOEQUIP_ITEM` : le serveur choisit l'emplacement |
| déposer sur l'icône du sac | `CMSG_AUTOSTORE_BAG_ITEM` : première case libre |
| Maj + clic sur une pile | `CMSG_SPLIT_ITEM` (… et la quantité) |
| jeter à la poubelle | `CMSG_DESTROYITEM` |

**Le serveur vérifie tout**, car le client pourrait mentir : l'emplacement correspond au type d'objet
(`InventoryType`), la classe et la race sont autorisées, le niveau requis est atteint, le personnage a la
**maîtrise** (étape 8) et la compétence requise, il sait manier deux armes (sort 674 « Ambidextrie »)
pour une arme dans la main gauche, il n'a pas d'arme à deux mains équipée pour un bouclier…

**Un refus**, c'est `SMSG_INVENTORY_CHANGE_FAILURE` : un code d'erreur et les guids des objets concernés.
Le client a déjà tous les messages en français (« Il faut être de niveau 3… », « Vous ne savez pas utiliser
ce type d'objet ») et remet l'objet à sa place.

**Une réussite**, c'est le nouvel état : les guids rangés dans `PLAYER_FIELD_INV_SLOT_*` et la tenue visible
`PLAYER_VISIBLE_ITEM_*`, qu'on envoie aussi aux joueurs proches pour qu'ils voient ta nouvelle arme.
Un objet « Lié quand équipé » reçoit le drapeau *lié* au moment où on l'équipe.

**Échanger deux objets dans la base** : la contrainte `UNIQUE (owner, slot)` refuserait de mettre un objet
dans une case encore occupée. On passe donc par des emplacements provisoires négatifs, dans une seule transaction.

**Arme à deux mains** : comme dans le vrai jeu, l'objet de la main gauche retourne tout seul dans le sac.

## Notes de cours : le combat

**Le combat est une horloge.** Une boucle tourne toutes les 100 ms (`CombatManager.loop`). À chaque tour, le
minuteur d'attaque de chaque combattant diminue ; à zéro, si la cible est à portée, un coup part et le minuteur
repart à la vitesse de l'arme (2,00 = 2000 ms). La portée de mêlée = allonge de l'attaquant + allonge de la cible
+ 1,33 m (au moins 5 m), comme `CanReachWithMeleeAttack` de CMaNGOS.

**Les paquets d'un combat :**

| Paquet | Rôle |
|---|---|
| `CMSG_ATTACKSWING` / `CMSG_ATTACKSTOP` | le joueur lance / arrête l'attaque automatique |
| `SMSG_ATTACKSTART` / `SMSG_ATTACKSTOP` | « A attaque B » / fin (dernier champ = 1 si la cible est morte) |
| `SMSG_ATTACKERSTATEUPDATE` | un coup : degâts, touché / raté / critique (les chiffres qui sautent) |
| `SMSG_ATTACKSWING_NOTINRANGE` | « Vous êtes trop loin » |
| `SMSG_MONSTER_MOVE` | le monstre court : départ, durée, point d'arrivée (le client anime tout seul) |
| `SMSG_LOG_XPGAIN` / `SMSG_LEVELUP_INFO` | expérience gagnée / nouveau niveau |
| `CMSG_REPOP_REQUEST` | le bouton « Libérer l'esprit » |

**La vie n'est qu'un champ** (`UNIT_FIELD_HEALTH`). Chaque coup la baisse et on envoie le nouveau chiffre à tous
ceux qui voient la créature ; à 0 le client joue l'animation de mort. Les épées croisées du portrait, c'est le drapeau
`UNIT_FLAG_IN_COMBAT`, et la cible d'une créature est dans `UNIT_FIELD_TARGET`.

**Les dégâts du joueur** = dégâts de l'arme (`dmg_min1`/`dmg_max1`) + puissance d'attaque / 14 × vitesse.
La puissance d'attaque dépend de la classe (voleur : force + agilité + niveau × 2 − 20).
5 % de coups ratés, 5 % de critiques (× 2). La rage du guerrier monte avec les coups donnés et reçus.

**Le monstre riposte** : il prend pour cible le premier qui le frappe, court vers lui (`SMSG_MONSTER_MOVE`, en ligne
droite), frappe avec `MinMeleeDmg`-`MaxMeleeDmg`. S'il s'éloigne de plus de 40 m de chez lui, ou si sa cible meurt ou
part, il **abandonne** : il rentre en courant, récupère toute sa vie, et ignore les coups pendant ce temps.

**L'expérience** suit `MaNGOS::XP::Gain` : (niveau × 5 + 45), +5 % par niveau d'écart (jusqu'à +20 %) si le monstre
est plus fort, moins s'il est plus faible, rien s'il est « gris », × 2,5 pour un élite. Au niveau suivant
(`player_xp_for_level`), on recalcule caractéristiques, vie et mana (`player_levelstats`, `player_classlevelstats`),
on remplit la vie, et les compétences d'armes montent à niveau × 5.

**Mort et réapparition** : le corps reste jusqu'à la fin du délai `spawntimesecsmin` de la table `creature`, puis
une créature neuve est recréée à sa place.

**Simplifications** : pas d'esquive, de parade ni d'armure ; à la mort on ressuscite sur place avec la moitié de sa vie (pas de fantôme ni de cimetière).

## Notes de cours : le butin

**D'où vient le butin.** `creature_template.LootId` désigne une liste dans `creature_loot_template`, et
`MinLootGold`/`MaxLootGold` donnent l'argent. Chaque ligne de la liste :

| Colonne | Sens |
|---|---|
| `ChanceOrQuestChance` | chance en % ; **négative** = objet de quête (seulement si on a la quête) |
| `groupid` | 0 = tiré indépendamment ; sinon le groupe donne **au plus un** objet |
| `mincountOrRef` | quantité minimale, ou si **négatif** : renvoi vers `reference_loot_template` |
| `maxcount` | quantité maximale (ou nombre de tirages de la référence) |

Les références sont des listes partagées : « objets gris de niveau 1 à 5 » (60000) sert à des centaines de monstres.
Dans un groupe, on cumule d'abord les objets qui ont une chance précise ; si aucun ne sort, on en prend un au hasard
parmi ceux à chance 0 (équiprobables). C'est exactement `LootTemplate::Process` et `LootGroup::Roll` de CMaNGOS :
sur 3000 kobolds tirés, la Bougie fondue sort 29,9 % du temps pour 29,8 % dans la table.

**Le corps scintille** grâce au drapeau `UNIT_DYNFLAG_LOOTABLE` (bit 0 de `UNIT_DYNAMIC_FLAGS`), retiré quand
tout a été pris. Seul le joueur qui a frappé en premier peut piller.

**Les paquets** : `CMSG_LOOT` → `SMSG_LOOT_RESPONSE` (argent + liste des objets avec leur case) ;
`CMSG_LOOT_MONEY` → `SMSG_LOOT_CLEAR_MONEY` ; `CMSG_AUTOSTORE_LOOT_ITEM` (case) → `SMSG_LOOT_REMOVED`, l'objet
rangé dans le sac (avec empilement) et le message « Vous recevez le butin » ; `CMSG_LOOT_RELEASE` →
`SMSG_LOOT_RELEASE_RESPONSE`. Maj + clic pour tout ramasser fonctionne tout seul : le client envoie un paquet par objet.

**Simplifications** : pas d'objets de quête ni de conditions, pas de partage en groupe, et un corps vidé reste
jusqu'à la réapparition.

## Notes de cours : les monstres agressifs

**Qui est hostile à qui ?** Chaque unité a un *modèle de faction* (`UNIT_FIELD_FACTIONTEMPLATE`) : celui de sa race
pour un joueur (`ChrRaces.dbc`), la colonne `Faction` de `creature_template` pour un PNJ. Dans `FactionTemplate.dbc`,
chaque modèle a un groupe (joueurs, Alliance, Horde, monstres), des groupes amis, des **groupes ennemis**, et des
listes de factions explicitement ennemies ou amies. A est hostile à B si B est dans ses factions ennemies, sinon si
le groupe de B est dans ses groupes ennemis (`FactionTemplateEntry::IsHostileTo`).
C'est ce qui fait que le Kobold vermine (faction 25) est jaune et passif, que le Kobold manœuvre (26) est rouge et
attaque, et qu'un orc qui s'approche des gardes de Comté-du-Nord se fait attaquer.

**Le rayon d'aggro** (`Unit::GetAttackDistance`) : la portée de détection du monstre (colonne `Detection`), moins 1 m
par niveau d'avance du joueur, plus 1 m par niveau de retard (25 niveaux au plus), jamais moins de 5 m ni plus de 45 m.
Deux fois par seconde, le serveur regarde les créatures visibles de chaque joueur.

**Ceux qui n'attaquent jamais d'eux-mêmes** : les civils (`Civilian`), le drapeau `CREATURE_EXTRA_FLAG_NO_AGGRO_ON_SIGHT`
de `ExtraFlags`, et les créatures marquées non attaquables ou immunisées contre les joueurs (`UnitFlags`).

**Simplification** : pas de ligne de vue (un monstre derrière un mur te voit quand même), et un monstre ne prévient
pas ses voisins (pas d'appel à l'aide).

## Notes de cours : les quêtes

**Les tables.** `quest_template` (une ligne par quête : niveaux, prérequis, textes, objectifs, récompenses),
`locales_quest` (les textes français, colonnes `*_loc2`), `creature_questrelation` (qui **donne** la quête) et
`creature_involvedrelation` (qui la **termine**). Les 4245 quêtes sont chargées en mémoire au démarrage.

**Le « ! » et le « ? »** : quand un PNJ apparaît, le client envoie `CMSG_QUESTGIVER_STATUS_QUERY` et le serveur
répond un numéro (`getDialogStatus` de CMaNGOS) : 5 = « ! » jaune (quête disponible), 1 = « ! » gris (bientôt :
niveau trop bas), 7 = « ? » jaune (à rendre), 3 = « ? » gris (en cours), 2 = rien (quête grise, trop facile).
Après chaque changement (quête acceptée, terminée, rendue, niveau gagné), le serveur renvoie les symboles de tous
les donneurs visibles.

**Peut-on prendre la quête ?** Race et classe (`RequiredRaces`, `RequiredClasses`, des masques), niveau minimum,
pas déjà faite (sauf répétable), quêtes préalables : `PrevQuestId` (positif = rendue, négatif = en cours), plus
les quêtes dont le `NextQuestId` pointe vers celle-ci. Un seul prérequis rempli suffit, comme dans CMaNGOS.
`ExclusiveGroup` : une seule quête du groupe.

**Le journal est dans les champs du joueur** : 20 emplacements de 3 champs à partir de `PLAYER_QUEST_LOG_1_1` —
le numéro de la quête, puis 4 compteurs de 6 bits (les monstres tués) et un octet d'état (bit 0 = terminée).
Le client demande les textes avec `CMSG_QUEST_QUERY` et compte lui-même les objets dans les sacs.
Côté serveur, l'état est sauvegardé dans la table `quest_status`.

**Le parcours :**

| Étape | Paquets |
|---|---|
| parler au PNJ | `CMSG_QUESTGIVER_HELLO` ou `CMSG_GOSSIP_HELLO` → liste des quêtes, ou le détail s'il n'y en a qu'une |
| lire la quête | `CMSG_QUESTGIVER_QUERY_QUEST` → `SMSG_QUESTGIVER_QUEST_DETAILS` |
| accepter | `CMSG_QUESTGIVER_ACCEPT_QUEST` → la quête entre dans le journal (+ la lettre à porter, `SrcItemId`) |
| tuer | `SMSG_QUESTUPDATE_ADD_KILL` (« Kobold vermine tué : 3/10 ») |
| ramasser | `SMSG_QUESTUPDATE_ADD_ITEM` ; les objets de quête (chance négative dans le butin) ne tombent que si on en a besoin |
| objectifs remplis | `SMSG_QUESTUPDATE_COMPLETE` (« … (Terminée) ») |
| rendre | `CMSG_QUESTGIVER_COMPLETE_QUEST` → `SMSG_QUESTGIVER_REQUEST_ITEMS` puis `SMSG_QUESTGIVER_OFFER_REWARD` |
| choisir la récompense | `CMSG_QUESTGIVER_CHOOSE_REWARD` → `SMSG_QUESTGIVER_QUEST_COMPLETE` (XP, argent, objets) |
| abandonner | `CMSG_QUESTLOG_REMOVE_QUEST` |

Une quête sans objectif (« Allez parler au maréchal McBride ») est terminée dès qu'on l'accepte.
Après une récompense, si le même PNJ donne la suite de la chaîne (`NextQuestInChain`), son détail s'ouvre tout seul.

**L'expérience d'une quête** vient de `RewMoneyMaxLevel` / 0,6, réduite si le joueur a plus de 5 niveaux d'avance
(`Quest::XPValue`).

**Simplifications** : pas de quêtes données par des objets ou des panneaux (« Avis de recherche »), pas
d'exploration de zones, pas de réputation, pas de quêtes à durée limitée, pas de partage en groupe, pas de sorts
en récompense.

## Notes de cours : les sacs

**Un sac est un objet qui contient des objets.** Il est créé avec le type `TYPEID_CONTAINER` (2) au lieu de
`TYPEID_ITEM`, et il a des champs en plus : `CONTAINER_FIELD_NUM_SLOTS` (son nombre de cases, la colonne
`ContainerSlots`) et 36 × 2 champs `CONTAINER_FIELD_SLOT_*` (le guid de l'objet rangé dans chaque case).
C'est vrai même quand le sac est rangé dans le sac à dos.

**Qui contient qui.** Un objet sur le joueur est référencé par `PLAYER_FIELD_INV_SLOT_*` ; un objet dans un sac,
par le champ `CONTAINER_FIELD_SLOT_*` **du sac**. Et chaque objet sait où il est : `ITEM_FIELD_CONTAINED` vaut le
guid du joueur ou celui du sac. Déplacer un objet entre deux sacs, c'est donc mettre à jour trois objets :
l'ancien contenant, le nouveau, et l'objet lui-même (`Inventory.link`).

**Une position, un seul nombre.** Le client parle en (sac, case) : sac 255 = le joueur, 19 à 22 = les sacs
équipés. Le serveur en fait un seul entier, qui est aussi la colonne `slot` de la base : 0-38 sur le joueur,
et `emplacement du sac × 100 + case` dans un sac (2003 = 4e case du sac en 20). La contrainte `UNIQUE (owner, slot)`
reste valable.

**Les règles** (comme CMaNGOS) : un sac ne va que dans les emplacements 19-22 ; on ne déplace ni ne détruit un sac
qui contient quelque chose (« Vous ne pouvez faire cela qu'avec des sacs vides ») ; un sac vide peut être rangé
dans un autre sac, mais pas dans lui-même ; un sac spécial n'accepte que sa famille d'objets (`ItemCanGoIntoBag` :
carquois → flèches, giberne → balles, sac d'âmes → fragments d'âme, sac d'herbes, d'enchanteur, d'ingénieur).

**Ranger automatiquement** (butin, achats, récompenses de quête) remplit d'abord les piles existantes, puis le
sac à dos, puis les sacs dans l'ordre, en sautant les sacs spéciaux qui ne conviennent pas.

## Notes de cours : les sorts

**Tout est dans `Spell.dbc`.** Un sort, c'est une ligne de 173 colonnes : son école (feu, givre…), son coût et
son type de puissance (mana, rage, énergie), son temps d'incantation (`SpellCastTimes.dbc`), sa portée
(`SpellRange.dbc`), sa durée (`SpellDuration.dbc`), sa recharge, et surtout **3 effets**. Chaque effet a un
numéro (2 = dégâts, 10 = soins, 6 = aura…), une cible (1 = soi, 6 = un ennemi, 21 = un allié) et une valeur :
`points de base + 1d(dés)`. Boule de feu rang 1 : 13 + 1d9, soit 14 à 22 dégâts, et un 2e effet « aura de dégâts
périodiques » de 1 toutes les 2 secondes.

**Le parcours d'un sort :**

| Étape | Paquets |
|---|---|
| le joueur lance | `CMSG_CAST_SPELL` : numéro du sort + cibles (un masque, puis le guid compressé) |
| refus | `SMSG_CAST_RESULT` + une raison : le client affiche « Pas assez de mana », « Hors de portée »… |
| incantation | `SMSG_SPELL_START` (la barre) ; si on bouge : `SMSG_SPELL_FAILURE` (interrompu) |
| le sort part | `SMSG_SPELL_GO` (l'animation), puis le coût est payé et la recharge commence |
| dégâts | `SMSG_SPELLNONMELEEDAMAGELOG` (« Votre Boule de feu inflige 18 points de dégâts ») |
| soins | `SMSG_SPELLHEALLOG` |
| aura | les champs `UNIT_FIELD_AURA*` (l'icône) + `SMSG_UPDATE_AURA_DURATION` (le compte à rebours) |
| tic périodique | `SMSG_PERIODICAURALOG` |

**Les vérifications** : le sort est connu, pas en recharge (la sienne, celle de sa catégorie, et la recharge
globale de 1,5 s), assez de puissance, une cible vivante et à portée (la portée de mêlée pour les attaques du
voleur et du guerrier), pas amicale pour un sort offensif, et des points de combo pour un coup de grâce.

**Les auras** sont des champs de l'unité : 48 cases (0-31 positives, 32-47 négatives), chacune avec le numéro du
sort, 4 bits de drapeaux (annulable, positive/négative), le niveau du lanceur et le nombre de charges. Clic droit
sur un buff : `CMSG_CANCEL_AURA`.

**Les attaques spéciales** : Attaque pernicieuse = dégâts de l'arme (vitesse « normalisée » : 1,7 pour une dague)
+ puissance d'attaque + bonus, et un point de combo si elle touche. Les points de combo sont des champs du joueur
(`PLAYER_FIELD_COMBO_TARGET` et un octet de `PLAYER_FIELD_BYTES`) ; Éviscération ajoute 5 dégâts par point et les
dépense. Frappe héroïque et Attaque du raptor remplacent le **prochain coup** de l'attaque automatique.

**Simplifications** : pas de bonus de dégâts des sorts ni de résistances ; les auras de caractéristiques
(Robustesse, Armure de givre…) s'affichent mais ne changent pas encore les chiffres ; pas de formes, de vrai
camouflage, d'invocations, d'enchantements d'arme ; les monstres ne lancent pas de sorts ; les auras ne sont pas
sauvegardées à la déconnexion.

## Notes de cours : les maîtres de classe

**Qui est maître de quoi.** Un PNJ avec le drapeau `UNIT_NPC_FLAG_TRAINER` (0x10). Sa colonne `TrainerType` dit
lequel : 0 = classe (seulement pour la classe `TrainerClass` — un maître mage n'entraîne pas un voleur), 1 = montures
(sa race), 2 = métiers, 3 = familiers. Ses sorts sont dans `npc_trainer` (et `npc_trainer_template`).

**Le piège : le sort « professeur ».** La colonne `spell` de `npc_trainer` n'est pas le sort appris : c'est un sort
dont l'effet 36 (*apprendre un sort*) désigne le vrai sort dans `EffectTriggerSpell`. Le client affiche le
professeur dans la liste, et c'est lui qu'il renvoie dans `CMSG_TRAINER_BUY_SPELL`.

**Vert, rouge ou gris** (`GetTrainerSpellState`) : gris = déjà connu ; rouge = niveau trop bas, rang précédent
manquant, compétence insuffisante ; vert = on peut l'apprendre. Les rangs viennent de `SkillLineAbility.dbc`
(colonne « rang suivant ») et de la table `spell_chain`. Un sort ne s'affiche que s'il convient à la race et à la
classe (`SkillLineAbility` + `SkillRaceClassInfo`).

**Apprendre** : `SMSG_TRAINER_BUY_SUCCEEDED`, puis `SMSG_LEARNED_SPELL` pour un nouveau sort, ou
`SMSG_SUPERCEDED_SPELL (ancien, nouveau)` pour un nouveau rang : le client remplace l'ancien rang dans le grimoire
**et dans les barres d'action**. Un sort peut apporter une compétence (Épées à une main → compétence Épées 1/30) et
une maîtrise d'arme. Les sorts appris sont sauvegardés (table `character_spell`) ; à la connexion, les rangs
remplacés ne sont pas envoyés.

**Les conditions** (`conditions.py`) : beaucoup de lignes de la base ont un `condition_id` — le texte d'accueil d'un
maître dépend de ta classe, le choix « Entraînez-moi » n'apparaît que pour sa classe… On gère les types courants :
race/classe (14), niveau (15), quête rendue/en cours/pas prise (8, 9, 22), sort connu (17), compétence (7), objet (2),
faction (6), sexe (35), et les combinaisons ET/OU/NON (-1, -2, -3).

## Notes de cours : les talents

**Un talent, c'est un sort.** `Talent.dbc` décrit chaque talent : son arbre, sa ligne (0-6), sa colonne et
jusqu'à 5 rangs — un sort par rang. Apprendre « Boule de feu améliorée » rang 2, c'est apprendre le sort 12338 et
oublier le rang 1 (11069). Le client regarde simplement quels sorts de rang on connaît pour dessiner ses arbres.
`TalentTab.dbc` donne les 3 arbres de chaque classe (masque de classes).

**Les points libres** sont un seul champ, `PLAYER_CHARACTER_POINTS1` = (niveau − 9) − points dépensés. On ne stocke
rien de plus : les points dépensés se recalculent à partir des sorts de talent connus (connexion, montée de niveau).

**Les règles** (`CMSG_LEARN_TALENT` : talent, rang demandé) : un point libre, un talent de sa classe, le rang précédent
déjà appris, 5 points par ligne déjà dépensés **dans le même arbre**, le talent prérequis (la flèche) au bon rang.
Réponse : `SMSG_REMOVED_SPELL` (ancien rang, uint16) puis `SMSG_LEARNED_SPELL` (nouveau rang).

**Oublier ses talents** : le maître de classe propose « I wish to unlearn my talents » (menu 4461, choix de type 16).
Le serveur envoie `MSG_TALENT_WIPE_CONFIRM` (guid du maître, prix) et le client affiche sa fenêtre de confirmation ;
s'il accepte, il renvoie `MSG_TALENT_WIPE_CONFIRM` (guid). Prix : 1 po, puis 5, 10, puis +5 po à chaque fois
(50 po au plus), mémorisé dans `characters.talent_reset_cost`.

**Limite** : la plupart des talents passifs modifient d'autres sorts (« −0,5 s d'incantation pour Boule de feu »…).
Ils s'apprennent et s'affichent, mais leurs effets ne sont pas encore appliqués. Les talents actifs (Explosion
pyrotechnique, Hémorragie…) se lancent comme les autres sorts.

## Notes de cours : les montures

**Une monture, c'est une aura.** « Cheval bai » (458) pose deux auras : la 78 *MOUNTED*, dont la valeur divers est
une créature (284, « Riding Horse (Brown) ») dont on prend le modèle, et la 32 *MOD_INCREASE_MOUNTED_SPEED* (+60 %,
+100 % pour une monture épique). Être monté = deux champs : `UNIT_FIELD_MOUNTDISPLAYID` (le modèle du cheval) et le
drapeau `UNIT_FLAG_MOUNT` (0x2000). Le client dessine le cheval et l'animation tout seul.

**La vitesse, c'est le serveur qui la décide.** Le serveur envoie `SMSG_FORCE_RUN_SPEED_CHANGE` (guid, compteur,
vitesse) au joueur, qui confirme avec `CMSG_FORCE_RUN_SPEED_CHANGE_ACK`, et `MSG_MOVE_SET_RUN_SPEED` aux autres.
Course de base : 7 m/s, donc 11,2 m/s à cheval. La vitesse fait aussi partie du bloc de création : un joueur qui
arrive en vue d'un cavalier le voit directement courir à la bonne allure.

**Les auras « fixes »** (`Aura.statics`) : contrairement aux auras périodiques (dégâts, soins dans le temps), elles
agissent quand elles arrivent et quand elles partent. L'`AuraManager` prévient `mounts.on_aura_change`, qui pose ou
retire le modèle et recalcule la vitesse (le plus gros bonus de monture si monté, sinon le plus gros bonus de vitesse,
puis le plus fort ralentissement).

**Les règles** :
- les brides demandent le niveau 40 et la compétence **Monte** (762) à 75 ; elle s'apprend chez le maître des
  montures de sa race (« Monte (apprenti) », 90 po), dont le sort enseigné (33388) a l'effet 118 *SKILL* ;
- pas de monture en combat (attribut 0x10000000 du sort) ;
- on descend : clic droit sur le buff, en réutilisant la bride, en lançant un autre sort, en attaquant, en entrant
  dans l'eau (interruption 0x80 de l'aura) ou en mourant.

**Commande de test** : `.objet <id> [nombre]` crée un objet dans les sacs (ex. `.objet 5656`, Bride de cheval bai).

## Notes de cours : les groupes

**Inviter.** `/inviter Bob` envoie `CMSG_GROUP_INVITE` (nom). Bob reçoit `SMSG_GROUP_INVITE` (nom de l'inviteur) et
voit la fenêtre d'invitation ; l'inviteur reçoit `SMSG_PARTY_COMMAND_RESULT` (opération, nom, résultat), que le
client traduit (« Vous avez invité Bob », « Bob fait déjà partie d'un groupe »…). Comme dans CMaNGOS, le groupe
n'existe vraiment qu'à la première acceptation (`CMSG_GROUP_ACCEPT`) ; un refus (`CMSG_GROUP_DECLINE`) prévient le
chef avec `SMSG_GROUP_DECLINE`.

**La liste.** `SMSG_GROUP_LIST` est renvoyée à chaque membre à chaque changement : les *autres* membres (nom, guid,
en ligne), le guid du chef, puis la méthode de butin et le seuil de qualité. Une liste vide (24 octets à 0) fait
disparaître les cadres. Quitter (`CMSG_GROUP_DISBAND`), exclure (`CMSG_GROUP_UNINVITE` / `_GUID`), promouvoir
(`CMSG_GROUP_SET_LEADER` → `SMSG_GROUP_SET_LEADER`) ; un groupe de 2 qui perd un membre est dissous
(`SMSG_GROUP_DESTROYED`). Si le chef part, le premier membre en ligne prend sa place.

**Les cadres de groupe.** Quand on voit un membre, le client lit ses champs de valeurs comme pour n'importe qui.
Quand il est loin, le serveur envoie `SMSG_PARTY_MEMBER_STATS` : un masque puis seulement ce qui a changé (état, vie,
mana, niveau, zone, position sur la carte, buffs). Ici, un tour par seconde, seulement aux membres qui ne le voient
pas. `CMSG_REQUEST_PARTY_MEMBER_STATS` → `SMSG_PARTY_MEMBER_STATS_FULL` donne tout d'un coup.

**Expérience** (`Group::RewardGroupAtKill`) : membres vivants à moins de 74 m ; xp du membre non gris de plus haut
niveau × taux de groupe (1 ; 1 ; 1,166 ; 1,3 ; 1,4) × niveau du membre ÷ somme des niveaux (moitié + 1 si le
plus haut niveau du groupe trouve la créature grise). Chaque membre proche compte la créature pour ses quêtes.

**Butin.** « Chacun pour soi » : tous les membres proches peuvent piller le corps. « Chacun son tour » : le corps
revient au membre suivant. L'argent est partagé (`SMSG_LOOT_MONEY_NOTIFY`, « Votre part du butin »), le reste de la
division revient à celui qui pille. Les autres méthodes sont expliquées dans les notes de l'étape 21.

**Chat** : `/g` (type 1, `CHAT_MSG_PARTY`) est envoyé à tous les membres en ligne.

**Simplification** : les groupes vivent en mémoire. On retrouve son groupe après une déconnexion, mais pas après un
redémarrage du serveur (CMaNGOS les enregistre dans `groups` / `group_member`).

## Notes de cours : les GameObjects

**Ce qui les décrit.** `gameobject_template` (type, modèle, nom, taille et 24 valeurs `data0`-`data23` dont le sens
dépend du type), `gameobject` (les apparitions : position, orientation et quaternion de rotation, délai de
réapparition), `gameobject_addon` (état de départ), `locales_gameobject` (noms traduits).

**Côté client**, c'est comme une créature : un bloc de création (type 5, drapeaux `UPDATEFLAG_ALL | HAS_POSITION`)
puis les champs `GAMEOBJECT_*` (modèle, état, rotation, type…). Le nom et les 24 valeurs arrivent avec
`CMSG_GAMEOBJECT_QUERY`. Guid : `0xF110 << 48 | entrée << 24 | numéro d'apparition`. Ils sont rangés dans la même
grille que les créatures et apparaissent/disparaissent avec la visibilité.

**S'en servir** (`CMSG_GAMEOBJ_USE`, comme `GameObject::Use`) :
- porte, levier : l'état bascule (0 ouvert, 1 fermé) et revient tout seul après le délai du modèle ;
- chaise, banc : on est placé sur la place la plus proche, assis à la bonne hauteur ;
- panneau, livre : `SMSG_GAMEOBJECT_PAGETEXT`, puis le client lit les pages (`CMSG_PAGE_TEXT_QUERY`) ;
- donneur de quêtes (avis de recherche…) : la liste des quêtes, comme un PNJ (`gameobject_questrelation`) ;
- « goober » : objet à usage unique, peut compter pour une quête (objectif `ReqCreatureOrGOId` négatif).

**Les serrures.** Un objet avec serrure (`Lock.dbc`) ne passe pas par `CMSG_GAMEOBJ_USE` : le client lance lui-même
un sort à effet 33 *OPEN_LOCK* sur l'objet (« Ouverture », « Cueillette », « Minage »…, cible `TARGET_FLAG_OBJECT`
0x800). À la fin de l'incantation, le serveur vérifie la compétence requise (herboristerie, minage, crochetage),
tire le butin dans `gameobject_loot_template` et ouvre la fenêtre de butin. Cueillir ou miner fait monter la
compétence. Un coffre vidé disparaît et réapparaît après son délai.

**Les objets de quête** (Récolte de Milly…) ne scintillent et ne s'ouvrent que pour qui a besoin de leur contenu :
`GAMEOBJECT_DYN_FLAGS = 1`, calculé pour chaque joueur et recalculé quand ses quêtes ou son sac changent.

**Pas encore** : pièges (type 6), boîtes aux lettres, pêche, transports (bateaux, zeppelins), scripts liés aux objets.

## Notes de cours : le butin de groupe et les jets de dés

**Qui voit quoi.** Dans `SMSG_LOOT_RESPONSE`, chaque objet a un *type de case* : 0 normal (on peut le prendre),
1 « en vue » (un jet est en cours), 2 maître (le client du maître affiche la liste des membres). Un objet qu'un
joueur ne doit pas voir n'est pas envoyé du tout. Le serveur calcule ça pour chaque joueur
(`Loot::GetSlotTypeForSharedLoot`) :
- *chacun pour soi* : tout est libre pour tous ;
- *chacun son tour* : seul le membre dont c'est le tour voit le corps ; quand il referme la fenêtre, les autres
  peuvent prendre ce qui reste ;
- *butin de groupe* / *besoin avant cupidité* : sous le seuil de qualité, chacun son tour ; au-dessus, jet de dés ;
- *maître du butin* : sous le seuil, chacun son tour ; au-dessus, seul le maître voit l'objet et le donne.

Par défaut, un nouveau groupe est en *butin de groupe* avec le seuil « inhabituel » (vert), comme dans CMaNGOS.

**Les jets** (`GroupLootRoll`). À la première ouverture du corps, chaque objet au-dessus du seuil lance un jet
pour les membres qui ont droit au corps :
- `SMSG_LOOT_START_ROLL` (corps, case, objet, 60 000 ms, choix permis) ouvre la fenêtre de dés ; en *besoin avant
  cupidité*, « Besoin » est grisé pour qui ne peut pas utiliser l'objet (classe, race, maîtrise) ;
- `CMSG_LOOT_ROLL` (corps, case, choix : 0 passer, 1 besoin, 2 cupidité) ; `SMSG_LOOT_ROLL` annonce chaque choix ;
- quand tout le monde a choisi (ou après une minute) : `SMSG_LOOT_ROLL_WON` (le plus haut Besoin, sinon la plus
  haute Cupidité), et l'objet va directement dans les sacs du gagnant ; si tout le monde passe,
  `SMSG_LOOT_ALL_PASSED` et l'objet redevient libre.

**Maître du butin.** À l'ouverture, le maître reçoit `SMSG_LOOT_MASTER_LIST` (les membres qui ont droit au corps) ;
son client affiche un menu sur l'objet et renvoie `CMSG_LOOT_MASTER_GIVE` (corps, case, destinataire).

## Notes de cours : les échanges

**Le déroulement** (`TradeHandler.cpp` de CMaNGOS) :
1. A clique « Échanger » sur B : `CMSG_INITIATE_TRADE` (guid de B) ; B reçoit `SMSG_TRADE_STATUS` 1 (*BEGIN_TRADE*).
2. B accepte : `CMSG_BEGIN_TRADE` ; les deux reçoivent le statut 2 (*OPEN_WINDOW*) et la fenêtre s'ouvre.
3. Chacun pose des objets (`CMSG_SET_TRADE_ITEM` : case 0-6, sac, case du sac ; `CMSG_CLEAR_TRADE_ITEM`) et de l'argent
   (`CMSG_SET_TRADE_GOLD`). Le serveur envoie `SMSG_TRADE_STATUS_EXTENDED` : à chacun sa propre offre (0) et celle de
   l'autre (1) — argent, puis 7 cases de 15 valeurs (objet, modèle, quantité, charges, durabilité…).
4. Chacun clique « Échanger » : `CMSG_ACCEPT_TRADE` ; l'autre voit le bouton vert (statut 4). Quand les deux ont
   accepté, le serveur vérifie la place dans les sacs, déplace objets et argent, et envoie le statut 8 (*COMPLETE*).

**Personne ne peut tricher au dernier moment** : toute modification d'une offre annule les deux acceptations
(statut 7, *BACK_TO_TRADE*). En plus, chaque offre a un numéro de version : le client renvoie, dans
`CMSG_ACCEPT_TRADE`, la version de l'offre d'en face qu'il a vue. Si elle a changé entre-temps, son acceptation
ne compte pas.

**Ce qu'on ne peut pas échanger** : un objet lié (« Lié quand ramassé », objet de quête, « Lié quand équipé » déjà
porté), un objet équipé, un sac en place. La 7e case (« ne sera pas échangé ») sert aux sorts posés sur l'objet
de l'autre (enchantement, crochetage) : elle est affichée mais pas encore gérée.

**Annulation** : bouton « Annuler », mort, déconnexion, ou plus de 11 mètres entre les deux joueurs.

## Notes de cours : les guildes

**Fonder une guilde : la charte.** Le maître des guildes (drapeaux PNJ *petitioner* 0x200 et *tabard designer*
0x400) vend une Charte de guilde (objet 5863, 10 pa) avec le nom choisi (`CMSG_PETITION_BUY`). Le numéro de l'objet
sert de numéro de charte (`petition`) ; il est aussi écrit dans `ITEM_FIELD_ENCHANTMENT`, et c'est avec lui que le
client demande le contenu de la charte (`CMSG_PETITION_QUERY`). Pour la faire signer : clic droit sur la charte,
puis « Demander une signature » sur un joueur ciblé (`CMSG_OFFER_PETITION` → l'autre voit la charte et signe avec
`CMSG_PETITION_SIGN`). Avec assez de signatures, on la rend au maître des guildes (`CMSG_TURN_IN_PETITION`) :
la guilde est créée et les signataires en deviennent membres.

Sur un vrai serveur il faut 9 signatures. Ici c'est réglable dans `config.toml` :
`guild_charter_signatures = 9` (0 pour fonder une guilde seul et tester).

**Rangs et droits.** 5 à 10 rangs : 0 Maître de guilde, 1 Officier, 2 Vétéran, 3 Membre, 4 Initié. Chaque rang a
un masque de droits (écouter/parler sur /guilde et /officier, inviter, exclure, promouvoir, rétrograder, message
du jour, notes…), modifiable par le chef dans l'onglet « Contrôle de guilde ».

**Côté joueur**, deux champs suffisent : `PLAYER_GUILDID` et `PLAYER_GUILDRANK`. Ils sont publics : un joueur qui
en voit un autre demande le nom de sa guilde (`CMSG_GUILD_QUERY`) et affiche « <Les Ohana> » sous son nom.

**Les commandes** (/ginvite, /gpromote, /gdemote, /gremove, /gquit, /gleader, /gmotd, notes, rangs…) sont chacune
un paquet `CMSG_GUILD_*`. Le serveur répond par `SMSG_GUILD_COMMAND_RESULT` (une erreur : « Vous n'avez pas la
permission », « X n'est pas dans votre guilde »…) ou annonce le changement à toute la guilde avec
`SMSG_GUILD_EVENT` (promotion, arrivée, départ, nouveau chef, message du jour, connexion…).
`SMSG_GUILD_ROSTER` remplit la fenêtre de guilde, y compris les membres hors ligne (« il y a 3 jours », d'où la
nouvelle colonne `characters.logout_time`).

**Tabard** : le dessinateur de tabards ouvre l'éditeur (`MSG_TABARDVENDOR_ACTIVATE`) ; seul le chef peut
enregistrer un emblème (`MSG_SAVE_GUILD_EMBLEM`, 10 po).

**Stockage** (SQLite) : `guild`, `guild_rank`, `guild_member`, `petition`, `petition_sign`, comme les tables du
même nom dans la base `characters` de CMaNGOS.

## Notes de cours : les raids

**Un raid, c'est un groupe avec un drapeau.** Le chef clique « Convertir en raid » (`CMSG_GROUP_RAID_CONVERT`) :
le premier octet de `SMSG_GROUP_LIST` passe à 1, la limite passe de 5 à 40 joueurs, et chaque membre a désormais
un sous-groupe (0 à 7, affiché 1 à 8). L'octet de drapeaux de chaque membre dans la liste vaut
`sous-groupe | 0x80 si assistant`.

**La fenêtre de raid** :
- glisser un joueur dans un autre sous-groupe : `CMSG_GROUP_CHANGE_SUB_GROUP` (nom, sous-groupe), ou
  `CMSG_GROUP_SWAP_SUB_GROUP` (deux noms) pour échanger deux joueurs ;
- nommer un assistant : `CMSG_GROUP_ASSISTANT_LEADER` (guid, 1/0). Chef et assistants peuvent déplacer les gens,
  lancer l'appel, poser des marqueurs et utiliser /rw.

**Les discussions** : `/raid` (type 2) va à tout le raid ; les messages du chef s'affichent en « Chef de raid »
(type 0x57). `/rw` (type 0x58, avertissement de raid au centre de l'écran) est réservé au chef et aux assistants.
`/g` ne parle plus qu'à son propre sous-groupe.

**L'appel** (`MSG_RAID_READY_CHECK`) : vide, c'est le chef qui lance l'appel et tout le monde voit la fenêtre
« Prêt ? » ; avec un octet (1 prêt, 0 pas prêt), c'est la réponse d'un membre, renvoyée au chef.

**Les marqueurs** (`MSG_RAID_TARGET_UPDATE`) : 8 icônes (étoile, cercle, losange, triangle, lune, carré, croix,
crâne). 0xFF demande la liste ; sinon (icône, guid) pose un marqueur, et un même monstre n'en porte qu'un.
Ça marche aussi en groupe normal.

**Bonus de groupe** : `/roll` (`MSG_RANDOM_ROLL`, 1-100 par défaut, montré à tout le groupe) et le « ping » sur la
mini-carte (`MSG_MINIMAP_PING`).

**Les quêtes en raid** : comme dans CMaNGOS, une créature tuée en raid ne compte que pour les quêtes marquées
« de raid » (`QuestFlags & 0x40`), et les objets de quête des autres quêtes ne tombent pas.

**Pas encore** : les instances de raid et leurs sauvegardes (`SMSG_RAID_INSTANCE_INFO` répond une liste vide).

## Notes de cours : le courrier

**La boîte aux lettres** est un gameobject de type 19. Clic droit : le client ouvre la fenêtre et demande
`CMSG_GET_MAIL_LIST` (guid de la boîte). Chaque action sur le courrier renvoie ce guid : le serveur vérifie qu'on
est bien devant une boîte (`WorldSession::CheckMailBox`), on ne relève pas son courrier au milieu des bois.

**Envoyer** (`CMSG_SEND_MAIL`) : destinataire, sujet, texte, papier à lettres, un objet joint, de l'argent ou un
contre-remboursement (jamais les deux). Affranchissement : 30 pc. Refusé à soi-même, à l'autre faction, ou si le
destinataire a déjà 100 lettres. L'objet quitte les sacs tout de suite ; vers un autre compte, la lettre met
une heure à arriver (`mail_delivery_delay` dans `config.toml`). Réponse : `SMSG_SEND_MAIL_RESULT` (lettre,
action, erreur). Le destinataire connecté reçoit `SMSG_RECEIVED_MAIL` et voit l'icône de lettre près de la
mini-carte ; à la connexion, c'est pareil s'il a du courrier non lu.

**Lire et vider** : `CMSG_MAIL_MARK_AS_READ`, `CMSG_ITEM_TEXT_QUERY` (le texte est rangé à part, dans
`item_text`), `CMSG_MAIL_TAKE_MONEY`, `CMSG_MAIL_TAKE_ITEM`. Avec un contre-remboursement, on paie en prenant
l'objet, et l'argent part à l'expéditeur dans une nouvelle lettre. `CMSG_MAIL_RETURN_TO_SENDER` renvoie la lettre
avec son contenu ; `CMSG_MAIL_DELETE` l'efface (sauf un contre-remboursement, qu'on doit renvoyer).
« Copier » (`CMSG_MAIL_CREATE_TEXT_ITEM`) met dans les sacs une Lettre (objet 8383) dont
`ITEM_FIELD_ITEM_TEXT_ID` pointe vers le texte : on peut la relire n'importe où.

**Durée de vie** : 30 jours (3 avec contre-remboursement). Une lettre expirée qui contient un objet ou de
l'argent revient à l'expéditeur, les autres sont effacées.

**Simplification** : l'objet joint est gardé sous la forme (entrée, quantité) et recréé à l'arrivée ; une
durabilité entamée ou des charges utilisées ne voyagent pas.

## Notes de cours : l'hôtel des ventes

**Les maisons** (`AuctionHouse.dbc` : id, faction, % de dépôt, % de commission) : 1 Hurlevent, 2 Alliance,
3 Darnassus, 4 Fossoyeuse, 5 Thunder Bluff, 6 Horde, 7 Flots noirs (neutre : Baie-du-Butin, Gadgetzan,
Long-guet). Les maisons d'une même faction partagent leurs ventes ; la maison neutre a les siennes, avec un dépôt
et une commission plus élevés. La maison d'un commissaire-priseur se déduit de sa faction.

**Les paquets** :
- `MSG_AUCTION_HELLO` (pnj) → (pnj, maison) : la fenêtre s'ouvre ;
- `CMSG_AUCTION_LIST_ITEMS` : la recherche (nom, niveaux, emplacement, classe, sous-classe, qualité,
  « utilisable »), réponse par pages de 50 dans `SMSG_AUCTION_LIST_RESULT` ;
- `CMSG_AUCTION_SELL_ITEM` (objet, mise à prix, achat immédiat, durée 2/8/24 h) : l'objet quitte les sacs et on
  paie un dépôt = prix de vente au marchand × quantité × (durée ÷ 2 h) × % de dépôt de la maison ;
- `CMSG_AUCTION_PLACE_BID` : enchérir (au moins 5 % de plus, arrondis), ou acheter tout de suite si le prix
  atteint l'achat immédiat ;
- `CMSG_AUCTION_REMOVE_ITEM` : annuler. S'il y avait une enchère, le vendeur paie la commission et
  l'enchérisseur est remboursé ;
- `CMSG_AUCTION_LIST_OWNER_ITEMS` / `_BIDDER_ITEMS` : les onglets « Ventes » et « Enchères ».

**Le courrier fait le reste** : un enchérisseur dépassé est remboursé par une lettre « Surenchéri » ; à la vente,
l'acheteur reçoit l'objet (« Enchère gagnée ») et le vendeur reçoit le prix + son dépôt − la commission (« Enchère
réussie ») ; sans enchère à la fin du temps, l'objet revient au vendeur (« Enchère expirée ») et le dépôt est perdu.
Ces lettres ont le type 2 (*MAIL_AUCTION*) : l'expéditeur est la maison, et le client compose lui-même le sujet et
le texte à partir de « objet:0:action » et « acheteur:prix:achat immédiat:dépôt:commission ».

**Stockage** : table `auction` dans la base des personnages, comme dans CMaNGOS.

## Notes de cours : la banque

**La banque, ce sont juste d'autres cases du joueur**, à la suite du sac à dos : 39-62 pour les 24 cases,
63-68 pour les 6 emplacements de sacs de banque, et 6300+ pour le contenu d'un sac de banque (emplacement × 100
+ case, exactement comme les sacs équipés). Les champs se suivent : `PLAYER_FIELD_INV_SLOT_HEAD + 2 × position`
marche de 0 à 68. Le client reçoit tous les objets de la banque dès la connexion ; il ne les affiche que quand
la fenêtre est ouverte.

**Les paquets** :
- `CMSG_BANKER_ACTIVATE` (pnj) → `SMSG_SHOW_BANK` (pnj), ou le choix « banque » du dialogue (type 9) ;
- déplacer : les mêmes paquets que l'inventaire (`CMSG_SWAP_ITEM`, `CMSG_SWAP_INV_ITEM`, `CMSG_SPLIT_ITEM`…)
  avec les positions de la banque. Le serveur vérifie qu'on est toujours devant le banquier, sinon « Vous êtes
  trop loin de la banque » ;
- `CMSG_AUTOBANK_ITEM` (clic droit sur un objet des sacs) et `CMSG_AUTOSTORE_BANK_ITEM` (clic droit sur un objet
  de la banque) : d'abord sur les piles existantes, puis dans la première case libre ;
- `CMSG_BUY_BANK_SLOT` : acheter un emplacement de sac de banque (`BankBagSlotPrices.dbc` : 10 pa, 1 po, 10 po,
  25 po, 50 po, 100 po). Le nombre acheté est le 3e octet de `PLAYER_BYTES_2` (colonne `characters.bank_slots`) ;
  `SMSG_BUY_BANK_SLOT_RESULT` n'est envoyé qu'en cas d'échec.

Comme dans CMaNGOS, ce qui est à la banque ne compte pas pour les quêtes et ne reçoit jamais le butin.

## Notes de cours : les instances de donjons

**Une carte, plusieurs copies.** `Map.dbc` (colonne 2) dit si une carte est le monde (0), un donjon (1), un raid
(2) ou un champ de bataille (3). Pour les donjons et les raids, chaque groupe reçoit sa propre copie, avec ses
propres monstres. Ici une instance est un simple numéro : joueurs, créatures et objets ont un attribut `instance`
(0 = le monde ouvert) et les grilles de visibilité sont rangées par `(carte, instance, case)`. Au démarrage, les
créatures et objets des cartes instanciées ne sont pas posés dans le monde : ce sont des **modèles**, copiés avec
de nouveaux GUID à chaque création d'instance (`instances.py`).

**À qui appartient une instance.** En groupe, au groupe : tous les membres arrivent dans la même copie. Seul, au
joueur ; s'il forme ensuite un groupe dont il est le chef, son instance passe au groupe. Un joueur qui se retrouve
dans une instance qui n'est plus la sienne (exclu, groupe dissous) reçoit `SMSG_RAID_GROUP_ONLY` (60 000 ms) : le
compte à rebours s'affiche, puis il est renvoyé à son foyer. Les MJ en sont dispensés, comme dans CMaNGOS. Une
instance vide depuis `instance_unload_delay` secondes (30 min) est détruite. `CMSG_RESET_INSTANCES` (clic droit
sur son portrait) la détruit tout de suite si personne n'est dedans : `SMSG_INSTANCE_RESET (carte)`, sinon
`SMSG_INSTANCE_RESET_FAILED (raison 0, carte)`. Simplification : pas de sauvegarde de raid d'une semaine.

**Les portes : les déclencheurs de zone.** Le client connaît les zones d'`AreaTrigger.dbc` (une sphère ou une
boîte orientée) et envoie `CMSG_AREATRIGGER (id)` quand on y entre. Le serveur vérifie qu'on y est vraiment
(marge de 5 m), puis lit `areatrigger_teleport` : destination, niveau, objets et quête demandés. Un refus est un
texte jaune au milieu de l'écran, `SMSG_AREA_TRIGGER_MESSAGE (longueur, texte)`, ou `SMSG_TRANSFER_ABORTED`
(carte, raison, 0) quand le donjon est plein (5 joueurs, 40 pour un raid, qui demande aussi un groupe de raid).

**La téléportation lointaine.** Changer de carte, c'est un écran de chargement :
1. `SMSG_TRANSFER_PENDING (carte)` puis `SMSG_NEW_WORLD (carte, x, y, z, o)`. Le serveur retire le joueur du
   monde tout de suite ; le client charge la carte et **oublie tous les objets**, y compris lui-même ;
2. le client répond `MSG_MOVE_WORLDPORT_ACK` (vide) quand c'est chargé. Le serveur renvoie alors le bloc de
   création du joueur et de tous ses objets (`session.send_self_create`, le même code qu'à la connexion), puis
   `SMSG_INIT_WORLD_STATES`, et rejoint le monde : les joueurs et créatures de la copie apparaissent.
Les mouvements reçus pendant le chargement sont ignorés. La pierre de foyer utilise le même chemin : elle sort
enfin d'un donjon ou d'un autre continent. On se reconnecte dans sa copie si elle existe encore
(colonne `characters.instance_id`), sinon dans une copie neuve.

**Pour tester** : `.donjon` liste les donjons, `.donjon mortemines` mène à l'entrée (avec les conditions de la
porte, sauf pour un MJ), `.instance` donne le numéro de la copie et qui y est lié, `.tp <carte> <x> <y> <z>`
téléporte n'importe où (`.gps` donne la position actuelle).

## Notes de cours : les duels

**La demande est un sort.** `/duel` lance le sort 7266 « Duel » sur un joueur. Son effet 83 (`SPELL_EFFECT_DUEL`)
fait apparaître un objet du décor, le drapeau de duel (gameobject 21680, la colonne « divers » de l'effet), à
mi-chemin entre les deux joueurs. Les deux reçoivent `SMSG_DUEL_REQUESTED (drapeau, demandeur)` et leur champ
public `PLAYER_DUEL_ARBITER` prend le GUID du drapeau. Refus : déjà en duel (`SPELL_FAILED_TARGET_DUELING`), ou
pas de duel ici (`SPELL_FAILED_NO_DUELING`) : dans un donjon, ou dans une zone sans le drapeau 0x40 dans
`AreaTable.dbc`, comme les capitales.

**Accepter, refuser.** `CMSG_DUEL_ACCEPTED` → `SMSG_DUEL_COUNTDOWN (3000)` aux deux. Trois secondes plus tard,
`PLAYER_DUEL_TEAM` vaut 1 chez le demandeur et 2 chez l'autre. C'est ce champ qui rend l'adversaire attaquable
chez le client : même drapeau, équipe différente, c'est un ennemi. `CMSG_DUEL_CANCELLED` avant le début annule
la demande (`SMSG_DUEL_COMPLETE 0`, sans gagnant) ; pendant le duel, c'est `/abandon`, et on a perdu.

**Joueur contre joueur.** Jusqu'ici, on ne frappait que des créatures. Une cible est maintenant `("creature", c)`
ou `("player", session)`, partout : attaque automatique (`combat.attack_target`, `player_hit`), sorts hostiles
(`casting.resolve_target`), dégâts d'arme, points de combo, dégâts dans le temps. Un seul arbitre décide si un
joueur peut en frapper un autre : `duels.can_attack(a, b)`, vrai seulement en duel l'un contre l'autre, après le
compte à rebours. Il est vérifié avant chaque coup, à la fin de chaque incantation et à chaque dégât : une Boule
de feu lancée pendant le duel et qui arrive après la fin ne fait rien. Les champs de bataille (étape 30)
n'auront qu'à élargir cet arbitre.

**La fin.** Le coup qui devrait tuer laisse 1 point de vie : le perdant supplie (`SMSG_EMOTE 20`). S'éloigner
à plus de 50 m du drapeau envoie `SMSG_DUEL_OUTOFBOUNDS` : 10 secondes pour revenir à moins de 40 m
(`SMSG_DUEL_INBOUNDS`), sinon c'est une fuite, comme se déconnecter ou changer de carte. Mourir d'autre chose
(un monstre) interrompt le duel, sans gagnant. Puis `SMSG_DUEL_COMPLETE (1)` aux deux et
`SMSG_DUEL_WINNER (0 gagné / 1 fui, gagnant, perdant)` à tous ceux qui voient le perdant : « X a vaincu Y en
duel ». Le drapeau disparaît, les debuffs que chacun a posés sur l'autre sont retirés, les points de combo sur
l'adversaire sont perdus et les deux champs reviennent à 0.

## Notes de cours : les champs de bataille

**La file d'attente.** Un maître de guerre a le drapeau `UNIT_NPC_FLAG_BATTLEMASTER` (0x800) et une ligne dans
`battlemaster_entry` (PNJ → type de champ de bataille). Le choix 12 de son dialogue, ou `CMSG_BATTLEMASTER_HELLO`,
ouvre la fenêtre : `SMSG_BATTLEFIELD_LIST (pnj, carte, 0, nombre, numéros des parties)`. « Rejoindre », c'est
`CMSG_BATTLEMASTER_JOIN (pnj, carte, partie, en groupe ?)`. Ensuite, un seul paquet suit le joueur :
`SMSG_BATTLEFIELD_STATUS (case, carte, 0, numéro, statut, temps…)`, avec le statut 1 en file, 2 invité (80 s pour
répondre), 3 dans la bataille, et un paquet vide quand c'est fini. Les joueurs sont rangés par tranche de niveau
(10-19, 20-29…) et par camp. Quand chaque camp a assez de monde (`MinPlayersPerTeam` de `battleground_template`,
5 pour le Goulet ; `battleground_min_players = 1` dans `config.toml` pour tester seul), une partie est créée.
`CMSG_BATTLEFIELD_PORT (carte, 1)` entre, `(carte, 0)` quitte la file.

**Une partie, c'est une instance.** La même mécanique que les donjons (étape 28) : une copie de la carte 489 avec
ses créatures et objets. Les objets liés à un « événement » (`gameobject_battleground` : 0 drapeau de l'Alliance,
1 drapeau de la Horde, 254 les portes) sont pilotés par `battleground.py`. On arrive au point de départ de son
camp (`WorldSafeLocs.dbc`). Après 2 minutes de préparation (`battleground_start_delay`, messages à 1 min et
30 s), les portes s'ouvrent (état 0) et les drapeaux apparaissent.

**Qui peut frapper qui.** Dans la partie, chacun reçoit `UNIT_FLAG_PVP` (0x1000) : le client sait alors qu'il
peut attaquer les joueurs de l'autre faction. Côté serveur, l'arbitre de l'étape 29 (`duels.can_attack`) dit
maintenant « en duel l'un contre l'autre, **ou** dans la même partie, dans deux camps différents ». Rien d'autre
n'a changé dans le combat.

**Les états du monde.** `SMSG_INIT_WORLD_STATES (carte, zone, nombre, [champ, valeur]…)` à l'arrivée, puis
`SMSG_UPDATE_WORLD_STATE (champ, valeur)` à chaque changement. C'est ce qui affiche le score en haut de l'écran :
1581/1582 captures, 1601 maximum (3), 1545/1546 état de chaque drapeau (0 base, 1 porté, -1 au sol),
2338/2339 l'icône « drapeau porté » à côté du score.

**Les drapeaux du Goulet.** Le drapeau ennemi est un objet de type 24 (FLAGSTAND). Le prendre, c'est l'utiliser :
il disparaît et le porteur reçoit l'aura du drapeau (23333 ou 23335, qui le dessine sur son dos). Le ramener
dans sa propre salle (déclencheur de zone 3646 Alliance, 3647 Horde) alors que son propre drapeau y est, c'est
une capture. Les deux drapeaux reviennent 23 s plus tard ; 3 captures donnent la victoire. Si le porteur meurt
ou part, le drapeau tombe : un objet de type 26 (FLAGDROP) à ses pieds. Un ennemi le reprend, un allié le rend à
sa base ; si personne n'y touche en 10 s, il revient seul.

**Mort et gardien des esprits.** « Libérer l'esprit » emmène au cimetière de son camp. Le gardien des esprits
ressuscite tout le monde toutes les 30 secondes, avec toute la vie et le mana ; `SMSG_AREA_SPIRIT_HEALER_TIME`
affiche le compte à rebours. Simplification : il n'y a toujours pas de fantôme, on attend mort au cimetière.

**Les scores et la fin.** `MSG_PVP_LOG_DATA` (touche H) : pour chaque joueur, coups fatals, victoires honorables
(le tueur et ses alliés à moins de 40 m), morts, honneur bonus, puis les captures et les drapeaux rendus. À la
fin : le vainqueur dans `MSG_PVP_LOG_DATA` et des marques d'honneur (3 au camp gagnant, 1 au perdant, par la
poste si les sacs sont pleins). Le statut annonce 120 000 ms avant la sortie automatique ; tout le monde est
alors renvoyé là où il avait rejoint la file. `CMSG_LEAVE_BATTLEFIELD` ou les portails de sortie
(déclencheurs 3669 et 3671) font partir plus tôt. Se déconnecter dans une partie fait revenir au même endroit à
la prochaine connexion.

**Simplifications.** Pas de points d'honneur ni de rang JcJ, pas de réputation. Le Goulet des Warsong est le seul
champ de bataille géré : Alterac et le bassin d'Arathi ont leurs maîtres de guerre, mais la file d'attente les
refuse avec un message.

