"""Admin commands. Run from the app folder inside the app's virtual environment.

  python manage.py add-user EMAIL --name "Full Name" --clients crs[,other] [--admin] [--portal-only]
  python manage.py set-password EMAIL [--visible]
  python manage.py disable-user EMAIL / enable-user EMAIL
  python manage.py remove-user EMAIL
  python manage.py list
  python manage.py new-secret        # random value for RS_SECRET_KEY or a push token
  python manage.py status            # what has been published for each client
"""
import argparse
import getpass
import json
import os
import secrets
import sys

from werkzeug.security import generate_password_hash

HERE = os.path.dirname(os.path.abspath(__file__))
INST = os.environ.get("RS_INSTANCE") or os.path.join(HERE, "instance")
USERS = os.path.join(INST, "users.json")


def load():
    try:
        with open(USERS, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return {"users": {}}


def save(d):
    os.makedirs(INST, exist_ok=True)
    tmp = USERS + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, indent=1)
    os.replace(tmp, USERS)
    os.chmod(USERS, 0o600)


def ask_password(visible=False):
    read = input if visible else getpass.getpass
    while True:
        p1 = read("New password (12+ characters): ").strip()
        if len(p1) < 12:
            print("Too short (%d characters)." % len(p1))
            continue
        if read("Repeat password: ").strip() != p1:
            print("Didn't match. Tip: add --visible to see what you type.")
            continue
        if visible:
            print("\033[2J\033[H", end="")
        return generate_password_hash(p1)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd")
    ap.add_argument("email", nargs="?")
    ap.add_argument("--name", default="")
    ap.add_argument("--clients", default="")
    ap.add_argument("--admin", action="store_true")
    ap.add_argument("--portal-only", action="store_true",
                    help="no password here; sign in through the Unscatter dashboard only")
    ap.add_argument("--visible", action="store_true")
    a = ap.parse_args(argv)
    d = load()
    u = d["users"]
    email = (a.email or "").strip().lower()

    if a.cmd == "new-secret":
        print(secrets.token_urlsafe(48))
        return 0
    if a.cmd == "list":
        for e, x in sorted(u.items()):
            flags = [f for f in ("admin", "disabled") if x.get(f)]
            if not x.get("hash"):
                flags.append("portal-only")
            print("%-36s %-22s clients=%s %s" % (e, x.get("name", ""), ",".join(x.get("clients", [])),
                                                " ".join(flags)))
        return 0
    if a.cmd == "status":
        try:
            with open(os.path.join(INST, "clients.json"), encoding="utf-8") as f:
                cl = json.load(f)["clients"]
        except FileNotFoundError:
            print("No instance/clients.json yet.")
            return 1
        for slug, c in cl.items():
            token_set = len(os.environ.get(c.get("push_token_env", ""), "")) >= 24
            path = os.path.join(INST, "rs_%s.json" % slug)
            got = "nothing published yet"
            if os.path.exists(path):
                with open(path, encoding="utf-8") as f:
                    s = json.load(f)
                got = "as of %s, received %s" % (s.get("asOf"), s.get("receivedAt"))
            token_word = "set" if token_set else "MISSING"
            print("%-10s %-28s token %-8s %s" % (slug, c.get("name", ""), token_word, got))
        return 0
    if not email or "@" not in email:
        print("Give an email address.")
        return 1
    if a.cmd == "add-user":
        if email in u:
            print("%s already exists. Use set-password or edit instance/users.json." % email)
            return 1
        clients = [c.strip() for c in a.clients.split(",") if c.strip()]
        if a.admin and not clients:
            clients = ["*"]
        if not clients:
            print("Give --clients (comma separated ids from clients.json), or --admin for all.")
            return 1
        entry = {"name": a.name or email, "clients": clients}
        if a.admin:
            entry["admin"] = True
        if not a.portal_only:
            entry["hash"] = ask_password(a.visible)
        u[email] = entry
    elif a.cmd == "set-password":
        if email not in u:
            print("No such user.")
            return 1
        u[email]["hash"] = ask_password(a.visible)  # also ends that user's open sessions
    elif a.cmd in ("disable-user", "enable-user"):
        if email not in u:
            print("No such user.")
            return 1
        u[email]["disabled"] = a.cmd == "disable-user"
    elif a.cmd == "remove-user":
        if u.pop(email, None) is None:
            print("No such user.")
            return 1
    else:
        print(__doc__)
        return 1
    save(d)
    print("Done.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
