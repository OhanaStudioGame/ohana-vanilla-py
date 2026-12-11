"""
Gestion des comptes en ligne de commande (calcule s et v en SRP6, comme CMaNGOS).

  python tools/account.py create NOM MOTDEPASSE [--gm 3]
  python tools/account.py password NOM NOUVEAUMOTDEPASSE
  python tools/account.py check NOM MOTDEPASSE      (verifie un mot de passe sans se connecter au jeu)
"""
import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ohana import config  # noqa: E402
from ohana.auth import srp6  # noqa: E402
from ohana.shared.database import Database  # noqa: E402


async def main():
    ap = argparse.ArgumentParser(description="Comptes du serveur ohana-vanilla-py")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("create")
    c.add_argument("name")
    c.add_argument("password")
    c.add_argument("--gm", type=int, default=0, help="niveau MJ (0 joueur ... 3 administrateur)")
    p = sub.add_parser("password")
    p.add_argument("name")
    p.add_argument("password")
    k = sub.add_parser("check")
    k.add_argument("name")
    k.add_argument("password")
    args = ap.parse_args()

    name = args.name.upper()
    if len(name) > 16 or len(args.password) > 16:
        sys.exit("Nom et mot de passe : 16 caracteres maximum (limite du client 1.12).")

    cfg = config.load()
    d = cfg["database"]
    db = Database(d["host"], d["port"], d["user"], d["password"], d["realmd"])
    row = await db.query_one("SELECT id, v, s FROM account WHERE username = %s", (name,))

    if args.cmd == "check":
        if not row:
            sys.exit("Compte %s inconnu." % name)
        _, v = srp6.make_verifier(name, args.password, int(row["s"], 16))
        print("Mot de passe CORRECT" if v == int(row["v"], 16) else "Mot de passe INCORRECT")
        return

    s, v = srp6.make_verifier(name, args.password)
    if args.cmd == "create":
        if row:
            sys.exit("Le compte %s existe deja." % name)
        await db.execute("INSERT INTO account (username, gmlevel, v, s, expansion, joindate)"
                         " VALUES (%s, %s, %s, %s, 2, NOW())",
                         (name, args.gm, srp6.to_db_hex(v), srp6.to_db_hex(s)))
        print("Compte %s cree (niveau MJ %d)." % (name, args.gm))
    else:
        if not row:
            sys.exit("Compte %s inconnu." % name)
        await db.execute("UPDATE account SET v = %s, s = %s, sessionkey = '' WHERE id = %s",
                         (srp6.to_db_hex(v), srp6.to_db_hex(s), row["id"]))
        print("Mot de passe de %s modifie." % name)


if __name__ == "__main__":
    asyncio.run(main())
