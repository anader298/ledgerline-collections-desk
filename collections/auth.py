"""Sign-in for the desk (v2, 10 Dec 2026; reviewer feedback: "no sign-in, rights depend on a name picked from a
dropdown").

Each person signs in with a name and a password. Rights then follow the signed-in name on the server side, as before
(queue_data.require_vp_finance, is_dana, plan_people), so nobody can act as Dana by picking her name.

Passwords live in state/users.json as salted PBKDF2-SHA256 hashes, never in plain text:

    python -I collections/auth.py set "Dana Ruiz"      # prompts for the password
    python -I collections/auth.py list

Demo mode (the default in this repo, so a reviewer can get in): a person with no stored password signs in with the
shared demo password, DESK_DEMO_PASSWORD (default "ledgerline-demo"). Set DESK_DEMO_LOGIN=0 to turn demo mode off;
then only people with a stored password can sign in. In a real deployment the desk sits behind the company's own
sign-in (SSO) and this file maps the SSO identity to the same names.
"""
from __future__ import annotations

import getpass
import hashlib
import hmac
import json
import os
import secrets
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
TOOL = HERE.parent
USERS_FILE = TOOL / "state" / "users.json"
ITERATIONS = 200_000


def demo_on() -> bool:
    return os.environ.get("DESK_DEMO_LOGIN", "1") != "0"


def demo_password() -> str:
    return os.environ.get("DESK_DEMO_PASSWORD", "ledgerline-demo")


def _load() -> dict:
    try:
        return json.loads(USERS_FILE.read_text())
    except (FileNotFoundError, ValueError):
        return {}


def _hash(password: str, salt: str) -> str:
    return hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), ITERATIONS).hex()


def set_password(name: str, password: str) -> None:
    if len(password) < 8:
        raise ValueError("use at least 8 characters")
    users = _load()
    salt = secrets.token_hex(16)
    users[name] = {"salt": salt, "hash": _hash(password, salt)}
    USERS_FILE.parent.mkdir(parents=True, exist_ok=True)
    USERS_FILE.write_text(json.dumps(users, indent=2))


def verify(name: str, password: str, allowed: list[str]) -> bool:
    """True when `name` is a desk user and the password matches their stored one (or, in demo mode with nothing
    stored for them, the demo password)."""
    if name not in allowed or not password:
        return False
    rec = _load().get(name)
    if rec:
        return hmac.compare_digest(_hash(password, rec["salt"]), rec["hash"])
    return demo_on() and hmac.compare_digest(password, demo_password())


def account_managers() -> list[str]:
    """Account managers named in the data room (they answer the dispute yes/no questions)."""
    try:
        import duckdb  # noqa: PLC0415
        con = duckdb.connect(str(TOOL / "build" / "collections.duckdb"), read_only=True)
        try:
            rows = con.execute("SELECT DISTINCT account_manager FROM raw.customers_customers "
                               "WHERE account_manager IS NOT NULL ORDER BY 1").fetchall()
        finally:
            con.close()
        return [r[0] for r in rows]
    except Exception:  # noqa: BLE001  (no database yet: the AM screen has nothing to show either)
        return []


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["set"] and len(argv) == 2:
        pw = getpass.getpass(f"New password for {argv[1]}: ")
        if pw != getpass.getpass("Again: "):
            print("The two entries differ; nothing changed.")
            return 1
        set_password(argv[1], pw)
        print(f"Password set for {argv[1]}.")
        return 0
    if argv[:1] == ["list"]:
        for n in sorted(_load()):
            print(n)
        return 0
    print(__doc__)
    return 1


if __name__ == "__main__":
    sys.exit(main())
