"""Unique names, simulated: many players (guests and accounts) come, refresh,
go for good, log out, take names, rename, sign up and sit in games. Every
answer of the server is checked against a small model of the rules, written
here on its own (not taken from db.py), and every combination of who wants
a name and who has it must come up at least once.

    python -m tools.name_simulator [--players 100] [--steps 3000] [--seed 1]

(Its own throwaway database.)

The rules (db.py, lobby_events.py):
  * accounts keep their name (and everything else)
  * a guest is a guest for one visit: their name is theirs while logged in;
    gone past GUEST_GRACE, or logged out, their login ends and the name is free
  * a name an account or a logged-in guest has: refused to guests (an
    account's own browser too: "Play as guest" makes a new guest)
  * a name an account has: refused to new accounts; a guest's: taken at once
  * a refused name comes with a free suggestion
"""
import argparse
import os
import random
import sys
import tempfile
from collections import Counter

NAMES = ["Ann", "ann", "ANN", "Bob", "bob", "Dana", "DANA", "Eli", "Gil", "Noa", " noa ", "Omer", "Rina", "Tal"]
PASSWORD = "secret-pass"


def key(name):
    return " ".join(name.split()).casefold()


def clean(name):
    return " ".join(name.split())


class Sim:
    def __init__(self, app, socketio, store, server_state, players, seed):
        self.app, self.socketio, self.store, self.server_state = app, socketio, store, server_state
        self.random = random.Random(seed)
        self.n = players
        self.people = []              # the model: {kind, name, id, http, io}; http None: gone for good
        self.seen = Counter()         # combinations that came up
        self.problems = []

    # ── the model ──────────────────────────────────────────────────────────

    def account(self, name, me=None):
        return any(p is not me and p["kind"] == "account" and key(p["name"]) == key(name) for p in self.people)

    def guest_holds(self, name, me=None):
        return any(p is not me and p["kind"] == "guest" and p["http"] is not None and key(p["name"]) == key(name)
                   for p in self.people)

    def free(self, name, me=None):
        return not self.account(name, me) and not self.guest_holds(name, me)

    def who_has(self, name, me=None):
        if me is not None and key(me["name"]) == key(name):
            return "self"
        if self.account(name, me):
            return "account"
        if self.guest_holds(name, me):
            return "guest here"
        if any(p["kind"] == "guest" and key(p["name"]) == key(name) for p in self.people):
            return "guest gone"
        return "free"

    def pick(self, extra=()):
        """A name to want: one from NAMES, someone's (in another spelling), or a new one."""
        r = self.random.random()
        if r < 0.45 and self.people:
            name = self.random.choice(self.people)["name"]
            return self.random.choice([name, name.upper(), name.lower(), f" {name} "])
        if r < 0.55:
            return f"Fresh{self.random.randrange(10_000)}"
        return self.random.choice(NAMES + list(extra))

    # ── checks ─────────────────────────────────────────────────────────────

    def check(self, ok, what):
        if not ok and len(self.problems) < 30:
            self.problems.append(what)
        return ok

    def answer(self, action, has, r, ok, what, me=None):
        """The server's answer to a name: as the model says, and a refusal offers a free name."""
        self.seen[(*action, has, "ok" if r.status_code == 200 else "refused")] += 1
        if not self.check((r.status_code == 200) == ok, f"{what} ({has}): {r.status_code}, expected ok={ok}"):
            return False
        if r.status_code != 200:
            s = r.get_json().get("suggestion")
            self.check(s is not None and self.free(s, me), f"{what}: suggestion {s!r} is not free")
        return r.status_code == 200

    def check_invariants(self, step):
        """No two hold one name, except a guest who was here when an account took it."""
        holding = {}
        for p in self.people:
            if p["kind"] == "account" or p["http"] is not None:
                holding.setdefault(key(p["name"]), []).append(p)
        for name, who in holding.items():
            accounts = [p for p in who if p["kind"] == "account"]
            guests = [p for p in who if p["kind"] == "guest"]
            self.check(len(accounts) <= 1, f"step {step}: two accounts named {name!r}")
            self.check(len(guests) <= 1, f"step {step}: {len(guests)} guests hold {name!r}")
            self.check(not (accounts and guests) or all(g.get("overlap") for g in guests),
                       f"step {step}: a guest holds the account name {name!r}")

    def check_logins(self, step):
        """Who the server says is logged in is who the model says."""
        for p in self.people:
            if p["http"] is not None:
                r = p["http"].get("/me")
                self.check(r.status_code == 200 and r.get_json()["id"] == p["id"],
                           f"step {step}: {p['name']!r} ({p['kind']}) is not logged in")

    # ── what players do ────────────────────────────────────────────────────

    def join(self, kind, name, r, http):
        p = {"kind": kind, "name": clean(name), "id": r.get_json()["id"], "http": http, "io": None}
        self.people.append(p)
        self.connect(p)

    def connect(self, p):
        p["io"] = self.socketio.test_client(self.app, flask_test_client=p["http"])

    def new_guest(self):
        name = self.pick()
        http = self.app.test_client()
        r = http.post("/login", json={"name": name})
        if not self.answer(("new guest",), self.who_has(name), r, self.free(name), f"new guest {name!r}"):
            if r.status_code == 200 or self.random.random() < 0.5:
                return
            name = r.get_json()["suggestion"]                               # takes the suggestion
            r = http.post("/login", json={"name": name})
            if not self.check(r.status_code == 200, f"new guest with the suggestion {name!r}: {r.status_code}"):
                return
        self.join("guest", name, r, http)

    def sign_up(self, p=None, name=None):
        """A new account, or the guest p becomes one (keeping their profile)."""
        if name is None and p is not None:
            others = [g for g in self.people if g is not p and g["kind"] == "guest" and g["io"] is not None]
            r = self.random.random()
            name = p["name"] if r < 0.4 else self.random.choice(others)["name"] if r < 0.6 and others else None
        name = name or self.pick()
        has = self.who_has(name, p)
        http = p["http"] if p is not None else self.app.test_client()
        r = http.post("/register", json={"name": name, "password": PASSWORD})
        if not self.answer(("sign up", "guest" if p else "new"), has, r, not self.account(name, p),
                           f"sign up {name!r}" + (f" by the guest {p['name']!r}" if p else ""), p):
            return
        for g in self.people:                               # a guest here keeps the name (two then)
            if g is not p and g["kind"] == "guest" and g["http"] is not None and key(g["name"]) == key(name):
                g["overlap"] = True
        if p is None:
            self.join("account", name, r, http)
            return
        self.check(r.get_json()["id"] == p["id"], "a guest who signed up got another profile")
        p.update(kind="account", name=clean(name), overlap=False)
        self.refresh(p)                                     # the page reconnects after a login

    def rename(self, p):
        name = self.pick([p["name"].upper()])
        r = p["http"].post("/login", json={"name": name})
        if self.answer(("rename",), self.who_has(name, p), r, self.free(name, p), f"rename {p['name']!r} -> {name!r}", p):
            self.check(r.get_json()["id"] == p["id"], "a renamed guest got another profile")
            p["name"], p["overlap"] = clean(name), False
            self.refresh(p)

    def account_plays_as_guest(self, p):
        """"Play as guest" in an account's browser: a new guest there (the account stays elsewhere)."""
        name = self.pick([p["name"]])
        r = p["http"].post("/login", json={"name": name})
        if self.answer(("account plays as guest",), self.who_has(name), r, self.free(name),
                       f"account {p['name']!r} plays as guest {name!r}"):
            if p["io"] is not None:
                p["io"].disconnect()
            g = {"kind": "guest", "name": clean(name), "id": r.get_json()["id"], "http": p["http"], "io": None}
            self.people.append(g)
            self.connect(g)
            p["http"], p["io"] = self.app.test_client(), None            # the account logs in again elsewhere
            self.check(p["http"].post("/login", json={"name": p["name"], "password": PASSWORD}).status_code == 200,
                       "the account can't log in again")

    def refresh(self, p):
        """A page refresh: gone and back within the grace."""
        if p["io"] is not None:
            p["io"].disconnect()
        self.connect(p)
        self.seen[("refresh", p["kind"])] += 1

    def leave(self, p):
        """Gone past GUEST_GRACE: what lobby_events' timer then does, done now."""
        if p["io"] is not None:
            p["io"].disconnect()
            p["io"] = None
        self.store.end_guest_visits({p["id"]})
        if p["kind"] == "guest":
            self.check(p["http"].get("/me").status_code == 401, f"guest {p['name']!r} still logged in after leaving")
            p["http"] = None
        else:
            self.check(p["http"].get("/me").status_code == 200, f"account {p['name']!r} logged out by leaving")
        self.seen[("leave", p["kind"])] += 1

    def come_back(self, p):
        self.connect(p)
        self.seen[("come back", p["kind"])] += 1

    def log_out(self, p):
        if p["io"] is not None:
            p["io"].disconnect()
            p["io"] = None
        p["http"].post("/logout")
        self.seen[("log out", p["kind"])] += 1
        if p["kind"] == "guest":
            p["http"] = None
        else:
            self.check(p["http"].post("/login", json={"name": p["name"].lower(), "password": PASSWORD})
                       .status_code == 200, f"account {p['name']!r} can't log in again")

    def start_game(self):
        here = [p for p in self.people if p["io"] is not None]
        if len(here) < 2:
            return
        a, b = self.random.sample(here, 2)
        a["io"].emit("create_lobby", {"name": "Sim", "difficulty": 4, "max_player": 2})
        room = next(m["args"][0]["id"] for m in a["io"].get_received() if m["name"] == "lobby_created")
        a["io"].emit("join_lobby", {"lobby_id": room})
        b["io"].emit("join_lobby", {"lobby_id": room})
        b["io"].emit("set_ready", {"lobby_id": room, "ready": True})
        a["io"].emit("start_game", {"lobby_id": room})
        if self.check(room in self.server_state.active_games, "a game didn't start"):
            self.seen[("game", a["kind"], b["kind"])] += 1

    # ── the run ────────────────────────────────────────────────────────────

    def step(self, i):
        here = [p for p in self.people if p["io"] is not None]
        away = [p for p in self.people if p["io"] is None and p["http"] is not None]
        guests = [p for p in here if p["kind"] == "guest"]
        accounts = [p for p in here if p["kind"] == "account"]
        choices = []
        if len(self.people) < self.n:
            choices += [(self.new_guest, 5), (self.sign_up, 1)]
        if here:
            choices += [(lambda: self.refresh(self.random.choice(here)), 2),
                        (lambda: self.leave(self.random.choice(here)), 3),
                        (lambda: self.log_out(self.random.choice(here)), 1), (self.start_game, 1)]
        if away:
            choices += [(lambda: self.come_back(self.random.choice(away)), 3)]
        if guests:
            choices += [(lambda: self.rename(self.random.choice(guests)), 3),
                        (lambda: self.sign_up(self.random.choice(guests)), 1),
                        (lambda: self.sign_up(name=self.random.choice(guests)["name"]), 1)]   # takes a guest's name
        if accounts:
            choices += [(lambda: self.account_plays_as_guest(self.random.choice(accounts)), 1)]
        if not choices:
            return
        self.random.choices([c for c, _ in choices], [w for _, w in choices])[0]()
        self.check_invariants(i)
        if i % 100 == 0:
            self.check_logins(i)

    def run(self, steps):
        for i in range(steps):
            self.step(i)
        self.check_logins(steps)
        for p in self.people:
            if p["io"] is not None:
                p["io"].disconnect()
        return self.seen, self.problems


# Every combination that must come up: (what, who has the name, the answer)
NEEDED = [
    *[("new guest", has, answer) for has, answer in (
        ("free", "ok"), ("account", "refused"), ("guest here", "refused"), ("guest gone", "ok"))],
    *[("sign up", who, has, answer) for who, has, answer in (
        ("new", "free", "ok"), ("new", "account", "refused"), ("new", "guest here", "ok"), ("new", "guest gone", "ok"),
        ("guest", "self", "ok"), ("guest", "free", "ok"), ("guest", "account", "refused"),
        ("guest", "guest here", "ok"))],
    *[("rename", has, answer) for has, answer in (
        ("self", "ok"), ("free", "ok"), ("account", "refused"), ("guest here", "refused"), ("guest gone", "ok"))],
    ("account plays as guest", "free", "ok"), ("account plays as guest", "account", "refused"),
    ("account plays as guest", "guest here", "refused"),
    *[(what, kind) for what in ("refresh", "leave", "log out") for kind in ("guest", "account")],
    ("come back", "account"),
    *[("game", a, b) for a in ("guest", "account") for b in ("guest", "account")],
]


def simulate(app, socketio, players=100, steps=3000, seed=1):
    """(the combinations that came up, problems found, the needed ones that didn't come up)"""
    import db as store
    import server_state
    with app.app_context():
        seen, problems = Sim(app, socketio, store, server_state, players, seed).run(steps)
    return seen, problems, [c for c in NEEDED if not seen[c]]


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--players", type=int, default=100)
    parser.add_argument("--steps", type=int, default=3000)
    parser.add_argument("--seed", type=int, default=1)
    args = parser.parse_args()
    folder = tempfile.TemporaryDirectory()
    os.environ["DATABASE_URL"] = f"sqlite:///{folder.name}/names.db"
    os.environ["MAIL_MODE"] = "test"
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    import tests.database          # noqa: F401  (passwords scrambled the quick way, as in the tests)
    import builtins
    say, builtins.print = builtins.print, lambda *a, **k: None       # the server's own lines
    from app import app, socketio
    seen, problems, missing = simulate(app, socketio, args.players, args.steps, args.seed)
    builtins.print = say
    width = max(len(" / ".join(c)) for c in seen)
    for combo, count in sorted(seen.items()):
        print(f"  {' / '.join(combo):<{width}}  {count}")
    print(f"\n{sum(seen.values())} actions, {len(seen)} combinations")
    for c in missing:
        print(f"NOT COVERED: {' / '.join(c)}")
    for p in problems:
        print(f"PROBLEM: {p}")
    sys.exit(1 if problems or missing else 0)


if __name__ == "__main__":
    main()
