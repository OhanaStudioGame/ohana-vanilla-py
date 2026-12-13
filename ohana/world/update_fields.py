"""
Champs de mise a jour du client 1.12.1 (extrait de src/game/Entities/UpdateFields.h de CMaNGOS Classic).

Chaque objet du jeu (joueur, PNJ, objet...) est un tableau de "champs" de 32 bits.
Le serveur envoie ces champs avec SMSG_UPDATE_OBJECT ; le client s'en sert pour TOUT :
la barre de vie, le niveau, le modele 3D, la race affichee, l'argent, l'experience...
Un joueur 1.12 en possede 1282 (PLAYER_END).
"""

# --- Object
OBJECT_FIELD_GUID = 0x00           # 2 champs (64 bits)
OBJECT_FIELD_TYPE = 0x02
OBJECT_FIELD_ENTRY = 0x03
OBJECT_FIELD_SCALE_X = 0x04        # flottant
OBJECT_END = 0x06

# --- Item (objets)
ITEM_FIELD_OWNER = OBJECT_END + 0x00             # 2 champs : guid du joueur proprietaire
ITEM_FIELD_CONTAINED = OBJECT_END + 0x02         # 2 champs : guid du conteneur (le joueur ou un sac)
ITEM_FIELD_CREATOR = OBJECT_END + 0x04           # 2 champs : « Cree par » (lettre : l'expediteur)
ITEM_FIELD_ITEM_TEXT_ID = OBJECT_END + 0x27      # texte d'une lettre (etape 25)
ITEM_FIELD_STACK_COUNT = OBJECT_END + 0x08
ITEM_FIELD_DURATION = OBJECT_END + 0x09
ITEM_FIELD_SPELL_CHARGES = OBJECT_END + 0x0A     # 5 champs
ITEM_FIELD_FLAGS = OBJECT_END + 0x0F
ITEM_FIELD_ENCHANTMENT = OBJECT_END + 0x10        # charte de guilde : son numero
ITEM_FIELD_DURABILITY = OBJECT_END + 0x28
ITEM_FIELD_MAXDURABILITY = OBJECT_END + 0x29
ITEM_END = OBJECT_END + 0x2A
CONTAINER_FIELD_NUM_SLOTS = ITEM_END + 0x00   # nombre de cases du sac
CONTAINER_FIELD_SLOT_1 = ITEM_END + 0x02      # 36 cases x 2 champs : guid de l'objet range dans la case
CONTAINER_END = ITEM_END + 0x4A

# --- Unit
UNIT_FIELD_AURA = OBJECT_END + 0x29              # 48 auras : le numero du sort (0-31 bonnes, 32-47 mauvaises)
UNIT_FIELD_AURAFLAGS = OBJECT_END + 0x59         # 4 bits par aura
UNIT_FIELD_AURALEVELS = OBJECT_END + 0x5F        # 1 octet par aura : niveau du lanceur
UNIT_FIELD_AURAAPPLICATIONS = OBJECT_END + 0x6B  # 1 octet par aura : nombre de charges - 1
UNIT_FIELD_TARGET = OBJECT_END + 0x0A        # 2 champs : guid de la cible (affichee aux autres)
UNIT_FIELD_HEALTH = OBJECT_END + 0x10
UNIT_FIELD_POWER1 = OBJECT_END + 0x11      # mana
UNIT_FIELD_POWER2 = OBJECT_END + 0x12      # rage
UNIT_FIELD_POWER4 = OBJECT_END + 0x14      # energie
UNIT_FIELD_MAXHEALTH = OBJECT_END + 0x16
UNIT_FIELD_MAXPOWER1 = OBJECT_END + 0x17
UNIT_FIELD_MAXPOWER2 = OBJECT_END + 0x18
UNIT_FIELD_MAXPOWER4 = OBJECT_END + 0x1A
UNIT_FIELD_LEVEL = OBJECT_END + 0x1C
UNIT_FIELD_FACTIONTEMPLATE = OBJECT_END + 0x1D
UNIT_FIELD_BYTES_0 = OBJECT_END + 0x1E     # race, classe, sexe, type d'energie
UNIT_FIELD_FLAGS = OBJECT_END + 0x28
UNIT_FIELD_BASEATTACKTIME = OBJECT_END + 0x78
UNIT_FIELD_OFFHANDATTACKTIME = OBJECT_END + 0x79
UNIT_FIELD_RANGEDATTACKTIME = OBJECT_END + 0x7A
UNIT_FIELD_BOUNDINGRADIUS = OBJECT_END + 0x7B   # flottant
UNIT_FIELD_COMBATREACH = OBJECT_END + 0x7C      # flottant
UNIT_FIELD_DISPLAYID = OBJECT_END + 0x7D
UNIT_FIELD_NATIVEDISPLAYID = OBJECT_END + 0x7E
UNIT_FIELD_MOUNTDISPLAYID = OBJECT_END + 0x7F
UNIT_FIELD_BYTES_1 = OBJECT_END + 0x84
UNIT_DYNAMIC_FLAGS = OBJECT_END + 0x89
UNIT_MOD_CAST_SPEED = OBJECT_END + 0x8B         # flottant
UNIT_NPC_FLAGS = OBJECT_END + 0x8D              # PNJ : dialogue, vendeur, maitre de classe, quetes...
UNIT_NPC_EMOTESTATE = OBJECT_END + 0x8E         # animation permanente (forgeron qui tape, etc.)
UNIT_FIELD_STAT0 = OBJECT_END + 0x90            # force, agilite, endurance, intelligence, esprit
UNIT_FIELD_BASE_MANA = OBJECT_END + 0x9C
UNIT_FIELD_BASE_HEALTH = OBJECT_END + 0x9D
UNIT_FIELD_BYTES_2 = OBJECT_END + 0x9E
UNIT_END = OBJECT_END + 0xB6

# --- Player
PLAYER_FLAGS = UNIT_END + 0x02
PLAYER_GUILDID = UNIT_END + 0x03
PLAYER_GUILDRANK = UNIT_END + 0x04
PLAYER_QUEST_LOG_1_1 = UNIT_END + 0x0A         # 20 quetes x 3 champs : id, compteurs + etat, minuteur
PLAYER_BYTES = UNIT_END + 0x05                  # peau, visage, coiffure, couleur des cheveux
PLAYER_BYTES_2 = UNIT_END + 0x06                # pilosite faciale, ..., etat de repos
PLAYER_BYTES_3 = UNIT_END + 0x07                # sexe, ivresse
PLAYER_VISIBLE_ITEM_1_0 = UNIT_END + 0x48           # modele de l'objet equipe ; 12 champs par emplacement
VISIBLE_ITEM_STRIDE = 12
PLAYER_FIELD_INV_SLOT_HEAD = UNIT_END + 0x12A       # 2 champs (un guid) par emplacement, de 0 a 38
PLAYER_FIELD_COMBO_TARGET = UNIT_END + 0x20E      # 2 champs : sur qui sont les points de combo
PLAYER_XP = UNIT_END + 0x210
PLAYER_NEXT_LEVEL_XP = UNIT_END + 0x211
PLAYER_SKILL_INFO_1_1 = UNIT_END + 0x212           # 128 competences x 3 champs : (id | palier << 16),
PLAYER_MAX_SKILLS = 128                             # (valeur | max << 16), bonus
PLAYER_CHARACTER_POINTS1 = UNIT_END + 0x392         # points de talent libres
PLAYER_FIELD_COINAGE = UNIT_END + 0x3DC
PLAYER_FIELD_BYTES = UNIT_END + 0x40A             # octet 1 : points de combo
PLAYER_AMMO_ID = UNIT_END + 0x40B
PLAYER_FIELD_WATCHED_FACTION_INDEX = UNIT_END + 0x431
PLAYER_END = UNIT_END + 0x446

# Types d'objets
TYPEID_ITEM = 1
TYPEID_CONTAINER = 2                          # un sac : un objet qui contient d'autres objets
TYPEID_UNIT = 3
TYPEID_PLAYER = 4
TYPEID_GAMEOBJECT = 5                         # portes, coffres, chaises, plantes, filons... (etape 20)
TYPEMASK_GAMEOBJECT = 0x20

# GameObjects (meme numerotation que CMaNGOS Classic)
GAMEOBJECT_CREATED_BY = OBJECT_END + 0x00     # 2 champs
GAMEOBJECT_DISPLAYID = OBJECT_END + 0x02
GAMEOBJECT_FLAGS = OBJECT_END + 0x03
GAMEOBJECT_ROTATION = OBJECT_END + 0x04       # 4 flottants (quaternion)
GAMEOBJECT_STATE = OBJECT_END + 0x08          # 0 actif (porte ouverte), 1 pret (fermee)
GAMEOBJECT_POS_X = OBJECT_END + 0x09
GAMEOBJECT_POS_Y = OBJECT_END + 0x0A
GAMEOBJECT_POS_Z = OBJECT_END + 0x0B
GAMEOBJECT_FACING = OBJECT_END + 0x0C
GAMEOBJECT_DYN_FLAGS = OBJECT_END + 0x0D      # 1 = activable (objet de quete qui scintille)
GAMEOBJECT_FACTION = OBJECT_END + 0x0E
GAMEOBJECT_TYPE_ID = OBJECT_END + 0x0F
GAMEOBJECT_LEVEL = OBJECT_END + 0x10
GAMEOBJECT_ARTKIT = OBJECT_END + 0x11
GAMEOBJECT_ANIMPROGRESS = OBJECT_END + 0x12
GAMEOBJECT_END = OBJECT_END + 0x14
HIGHGUID_ITEM = 0x4000            # guid d'un objet = 4000 << 48 | numero
HIGHGUID_UNIT = 0xF130            # guid d'une creature = F130 << 48 | entree << 24 | numero d'apparition
TYPEMASK_OBJECT, TYPEMASK_ITEM, TYPEMASK_UNIT, TYPEMASK_PLAYER = 0x01, 0x02, 0x08, 0x10
TYPEMASK_CONTAINER = 0x04

# Drapeaux
UNIT_FLAG_PLAYER_CONTROLLED = 0x08
UNIT_FLAG_IN_COMBAT = 0x80000                 # les epees croisees sur le portrait
UNIT_BYTE2_FLAG_SUPPORTABLE = 0x08
UNIT_BYTE2_FLAG_UNK5 = 0x20
UNIT_BYTE2_FLAG_AURAS = 0x10
REST_STATE_NORMAL = 0x02
POWER_MANA, POWER_RAGE, POWER_FOCUS, POWER_ENERGY = 0, 1, 2, 3
