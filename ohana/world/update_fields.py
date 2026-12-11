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

# --- Unit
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
PLAYER_BYTES = UNIT_END + 0x05                  # peau, visage, coiffure, couleur des cheveux
PLAYER_BYTES_2 = UNIT_END + 0x06                # pilosite faciale, ..., etat de repos
PLAYER_BYTES_3 = UNIT_END + 0x07                # sexe, ivresse
PLAYER_XP = UNIT_END + 0x210
PLAYER_NEXT_LEVEL_XP = UNIT_END + 0x211
PLAYER_FIELD_COINAGE = UNIT_END + 0x3DC
PLAYER_FIELD_WATCHED_FACTION_INDEX = UNIT_END + 0x431
PLAYER_END = UNIT_END + 0x446

# Types d'objets
TYPEID_UNIT = 3
TYPEID_PLAYER = 4
HIGHGUID_UNIT = 0xF130            # guid d'une creature = F130 << 48 | entree << 24 | numero d'apparition
TYPEMASK_OBJECT, TYPEMASK_UNIT, TYPEMASK_PLAYER = 0x01, 0x08, 0x10

# Drapeaux
UNIT_FLAG_PLAYER_CONTROLLED = 0x08
UNIT_BYTE2_FLAG_SUPPORTABLE = 0x08
UNIT_BYTE2_FLAG_UNK5 = 0x20
UNIT_BYTE2_FLAG_AURAS = 0x10
REST_STATE_NORMAL = 0x02
POWER_MANA, POWER_RAGE, POWER_FOCUS, POWER_ENERGY = 0, 1, 2, 3
