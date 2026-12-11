"""
Chiffrement des en-tetes de paquets du serveur de monde (client 1.12).

Apres la poignee de main, SEULS les en-tetes sont chiffres, pas le contenu :
  client -> serveur : 6 octets  (taille sur 2 octets big-endian + opcode sur 4 octets)
  serveur -> client : 4 octets  (taille sur 2 octets big-endian + opcode sur 2 octets)

L'algorithme est un simple chiffrement par flot base sur la cle de session K
(40 octets, issue de SRP6 a l'etape 1). Chaque sens a ses propres compteurs i et j :
l'etat avance a chaque octet, donc il ne faut jamais "sauter" un en-tete.
"""


class HeaderCrypt:
    def __init__(self, key: bytes):
        assert len(key) == 40
        self.key = key
        self.send_i = self.send_j = 0
        self.recv_i = self.recv_j = 0

    def encrypt(self, header: bytearray) -> bytearray:
        """Chiffre un en-tete sortant (en place)."""
        for t in range(len(header)):
            self.send_i %= len(self.key)
            x = ((header[t] ^ self.key[self.send_i]) + self.send_j) & 0xFF
            self.send_i += 1
            header[t] = self.send_j = x
        return header

    def decrypt(self, header: bytearray) -> bytearray:
        """Dechiffre un en-tete entrant (en place)."""
        for t in range(len(header)):
            self.recv_i %= len(self.key)
            x = ((header[t] - self.recv_j) & 0xFF) ^ self.key[self.recv_i]
            self.recv_i += 1
            self.recv_j = header[t]
            header[t] = x
        return header
