"""Unique names, simulated. Every run plays a full table of cases, each one
on purpose, in a random order (--seed) between random moves of many players:

  * 420 name cases: every way to want a name (WANTERS) x everything that can
    be true of that name (HOLDERS) x how it is typed (SPELLINGS)
  * 28 own-name cases: wanting the name one has already, in every spelling
  * 7 log in cases: an account's name and password, in every spelling
  * 9 new password cases: right, wrong or too short, while another device is
    in a game, away or logged out
  * 12 others: refresh, leave, come back, log out, start a game

Every answer of the server is checked twice: against the table and against a
small model of the rules, both written here on their own (not taken from
db.py). So are who is logged in afterwards, that whoever had the name still
has it, and that a suggested name can really be taken
(and another is offered when someone was quicker).

    python -m tools.name_simulator [--players 100] [--steps 1000] [--seed 1]

(--steps: the random moves; its own throwaway database. It fails if a rule is
broken or a case wasn't played.)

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


# Two of the many ways to fake a name (all of them: tests/test_names.py)
RUSSIAN = str.maketrans("aeocpxABEKMHOPCTX", "\u0430\u0435\u043e\u0441\u0440\u0445"
                        "\u0410\u0412\u0415\u041a\u041c\u041d\u041e\u0420\u0421\u0422\u0425")
ENGLISH = {theirs: ours for ours, theirs in RUSSIAN.items()}
INVISIBLE = str.maketrans("", "", "\u200b\u202e\u3164")


def key(name):
    return clean(name).translate(ENGLISH).casefold()


def clean(name):
    return " ".join(name.translate(INVISIBLE).split())


# ── The table of cases ───────────────────────────────────────────────────────

# Who wants a name: (who is in that browser now, where the name is sent)
WANTERS = {
    "new guest": (None, "/login"),
    "guest renames": ("guest", "/login"),
    "account plays as guest": ("account", "/login"),
    "new sign up": (None, "/register"),
    "guest signs up": ("guest", "/register"),
    "account's browser signs up": ("account", "/register"),
}
# What is true of that name: (may a guest take it, may a new account take it)
HOLDERS = {
    "free": (True, True),
    "account here": (False, False),
    "account away": (False, False),
    "account logged out": (False, False),
    "guest here": (False, True),
    "guest away": (False, True),               # connection lost, back within the grace
    "guest gone": (True, True),
    "guest logged out": (True, True),
    "guest renamed": (True, True),             # had it, has another now
    "account and guest": (False, False),       # the guest was there first
}
# (The names have an é: a database may know the capitals of English letters only.)
SPELLINGS = {
    "same": str,
    "capitals": str.upper,
    "small letters": str.lower,
    "spaces around": lambda name: f"  {name} ",
    "spaces inside": lambda name: name.replace(" ", "   "),
    "Russian lookalikes": lambda name: name.translate(RUSSIAN),
    "invisible characters": lambda name: "\u202e" + "\u200b".join(name) + "\u3164",
}
# Wanting the name one has: a guest may, an account's name is taken (in its own browser too)
OWN = {"guest renames": True, "guest signs up": True, "account plays as guest": False, "account's browser signs up": False}

NAME_CASES = [(w, h, s) for w in WANTERS for h in HOLDERS for s in SPELLINGS]
OWN_CASES = [(w, "own", s) for w in OWN for s in SPELLINGS]
OTHER_CASES = [*[(what, kind) for what in ("refresh", "leave", "come back", "log out") for kind in ("guest", "account")],
               *[("game", a, b) for a in ("guest", "account") for b in ("guest", "account")]]
LOGIN_CASES = [("log in with the password", s) for s in SPELLINGS]
PASSWORD_CASES = [("new password", how, other) for how in ("right", "wrong", "too short")
                  for other in ("other device here", "other device away", "other device logged out")]
CASES = NAME_CASES + OWN_CASES + LOGIN_CASES + PASSWORD_CASES + OTHER_CASES


def expected(wanter, has):
    if has == "own":
        return OWN[wanter]
    return HOLDERS[has][0 if WANTERS[wanter][1] == "/login" else 1]


class CaseFailed(Exception):
    """A case couldn't be prepared."""


class Sim:
    def __init__(self, app, socketio, store, server_state, players, seed):
        self.app, self.socketio, self.store, self.server_state = app, socketio, store, server_state
        from lib import limits
        self.limits = limits
        self.random = random.Random(seed)
        self.n = players
        self.people = []              # the model: {kind, name, id, http, io}; http None: gone for good
        self.seen = Counter()         # combinations that came up
        self.played = Counter()       # cases of the table (CASES)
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

    def start_game(self, a=None, b=None):
        if a is None:
            here = [p for p in self.people if p["io"] is not None]
            if len(here) < 2:
                return
            a, b = self.random.sample(here, 2)
        self.limits.clear()                                      # (this is about names, not how much one may make)
        a["io"].emit("create_lobby", {"name": "Sim", "difficulty": 4, "max_player": 2})
        room = next(m["args"][0]["id"] for m in a["io"].get_received() if m["name"] == "lobby_created")
        a["io"].emit("join_lobby", {"lobby_id": room})
        b["io"].emit("join_lobby", {"lobby_id": room})
        b["io"].emit("set_ready", {"lobby_id": room, "ready": True})
        a["io"].emit("start_game", {"lobby_id": room})
        if self.check(room in self.server_state.active_games, "a game didn't start"):
            self.seen[("game", a["kind"], b["kind"])] += 1

    # ── the table of cases ─────────────────────────────────────────────────

    def add(self, kind, name):
        """Someone new, for a case: a free name, so it must work."""
        http = self.app.test_client()
        r = (http.post("/login", json={"name": name}) if kind == "guest"
             else http.post("/register", json={"name": name, "password": PASSWORD}))
        if r.status_code != 200:
            raise CaseFailed(f"preparing the {kind} {name!r}: {r.status_code} {r.get_json()}")
        self.join(kind, name, r, http)
        return self.people[-1]

    def prepare(self, has, name, tag):
        """Make `has` (one of HOLDERS) true of the name. Returns who must still have it afterwards."""
        if has == "free":
            return []
        if has == "account and guest":                  # the guest was here first and keeps it
            guest = self.add("guest", name)
            account = self.add("account", name)
            guest["overlap"] = True
            return [guest, account]
        kind, state = has.split(" ", 1)
        p = self.add(kind, name)
        if state == "away":                             # connection lost, within the grace
            p["io"].disconnect()
            p["io"] = None
        elif state == "gone":
            self.leave(p)
        elif state == "logged out":
            self.log_out(p)
        elif state == "renamed":
            r = p["http"].post("/login", json={"name": f"Moved {tag}"})
            self.check(r.status_code == 200, f"preparing a renamed guest: {r.status_code}")
            p["name"] = f"Moved {tag}"
        return [p] if p["http"] is not None and state != "renamed" else []

    def play_name_case(self, case, tag):
        wanter, has, spelling = case
        name, what = f"Zoé {tag}", " / ".join(case)
        kind, path = WANTERS[wanter]
        me = self.add(kind, name if has == "own" else f"Me {tag}") if kind else None
        holders = self.prepare(has, name, tag) if has != "own" else []
        http = me["http"] if me else self.app.test_client()
        typed = SPELLINGS[spelling](name)
        ok = expected(wanter, has)
        mine = me if kind == "guest" else None          # (an account's browser: someone new asks)
        model = self.free(typed, mine) if path == "/login" else not self.account(typed, mine)
        self.check(ok == model, f"{what}: the table says {ok}, the model {model}")

        def ask(wanted):
            return http.post(path, json={"name": wanted} if path == "/login" else {"name": wanted, "password": PASSWORD})

        def logged_in():
            r = http.get("/me")
            return (r.get_json()["id"], r.get_json()["name"], r.get_json()["account"]) if r.status_code == 200 else None

        before = logged_in()
        r = ask(typed)
        if not self.check((r.status_code == 200) == ok, f"{what}: {r.status_code} {r.get_json()}, expected ok={ok}"):
            return
        got = typed
        if not ok:
            self.check(r.status_code == 400, f"{what}: refused with {r.status_code}")
            self.check(logged_in() == before, f"{what}: a refusal changed who is logged in: {before} -> {logged_in()}")
            first = r.get_json().get("suggestion")
            if not self.check(bool(first) and self.free(first, mine), f"{what}: suggestion {first!r} is not free"):
                return
            self.add("guest", first)                    # someone is quicker: now another one must be offered
            got = ask(typed).get_json().get("suggestion")
            if not self.check(bool(got) and self.free(got, mine), f"{what}: second suggestion {got!r} is not free"):
                return
            r = ask(got)
            if not self.check(r.status_code == 200, f"{what}: the suggestion {got!r} was refused"):
                return
        # who is logged in now: the right name and kind, the same person only if a guest asked
        now, becomes = logged_in(), "guest" if path == "/login" else "account"
        self.check(now is not None and now[1:] == (clean(got), becomes == "account"),
                   f"{what}: logged in as {now}, wanted {clean(got)!r} as {becomes}")
        same = now is not None and me is not None and now[0] == me["id"]
        self.check(same == (kind == "guest"), f"{what}: {'the same' if same else 'another'} profile")
        # whoever had the name still has it, and is still logged in
        for p in holders:
            r = p["http"].get("/me")
            self.check(r.status_code == 200 and (r.get_json()["id"], r.get_json()["name"]) == (p["id"], name),
                       f"{what}: the {p['kind']} who had the name lost it")
            if path == "/register" and ok and p["kind"] == "guest":
                p["overlap"] = True
        # the model
        if kind == "guest":
            me.update(kind=becomes, name=clean(got))
            self.refresh(me)
        else:
            if me:                                      # this account's browser is someone else's now
                me["io"].disconnect()
                me["http"], me["io"] = self.app.test_client(), None
                self.check(me["http"].post("/login", json={"name": me["name"], "password": PASSWORD})
                           .status_code == 200, f"{what}: the account can't log in again")
            self.people.append({"kind": becomes, "name": clean(got), "id": now and now[0], "http": http, "io": None})
            self.connect(self.people[-1])
        self.played[case] += 1

    def play_login_case(self, case, tag):
        """An account logs in on another device, its name typed in some way."""
        p = self.add("account", f"Zoé {tag}")
        http = self.app.test_client()
        r = http.post("/login", json={"name": SPELLINGS[case[1]](p["name"]), "password": PASSWORD})
        self.check(r.status_code == 200 and r.get_json()["id"] == p["id"] and http.get("/me").status_code == 200,
                   f"{' / '.join(case)}: {r.status_code} {r.get_json()}")
        self.check(p["http"].get("/me").status_code == 200, f"{' / '.join(case)}: the first device was logged out")
        self.played[case] += 1

    def play_password_case(self, case, tag):
        """An account changes its password: every other login ends, unless it was refused."""
        _, how, state = case
        what, new = " / ".join(case), "another-pass"
        p = self.add("account", f"Zoé {tag}")
        other, stolen = self.app.test_client(), self.app.test_client()
        cookie = self.store.SESSION_COOKIE
        stolen.set_cookie(cookie, p["http"].get_cookie(cookie).value)      # a copy of this browser's login
        self.check(other.post("/login", json={"name": p["name"], "password": PASSWORD}).status_code == 200,
                   f"{what}: the other device can't log in")
        if state != "other device logged out":
            io = self.socketio.test_client(self.app, flask_test_client=other)
            if state == "other device away":
                io.disconnect()
        else:
            other.post("/logout")

        def connections():
            return sum(q.player_id == p["id"] for q in self.server_state.players.values())

        before = connections()
        ok, other_in = how == "right", state != "other device logged out"
        r = p["http"].post("/account/password", json={"old": "not-the-one" if how == "wrong" else PASSWORD,
                                                      "new": "short" if how == "too short" else new})
        self.check(r.status_code == (200 if ok else 400), f"{what}: {r.status_code} {r.get_json()}")
        for who, client, stays in (("this browser", p["http"], True), ("the other device", other, other_in and not ok),
                                   ("the copied login", stolen, not ok)):
            self.check((client.get("/me").status_code == 200) == stays, f"{what}: {who} logged in should be {stays}")
        self.check(connections() == (0 if ok else before), f"{what}: {connections()} of {before} connections are open")
        for password, works in ((PASSWORD, not ok), (new, ok)):
            r = self.app.test_client().post("/login", json={"name": p["name"], "password": password})
            self.check((r.status_code == 200) == works, f"{what}: logging in with {password!r}: {r.status_code}")
        self.connect(p)                                                    # (the page comes back by itself)
        self.check(connections() == (1 if ok else before + 1), f"{what}: this browser can't connect again")
        self.played[case] += 1

    def play_other_case(self, case, tag):
        what, *kinds = case
        people = [self.add(kind, f"Other{i} {tag}") for i, kind in enumerate(kinds)]
        if what == "come back":
            people[0]["io"].disconnect()
            people[0]["io"] = None
        before = self.seen[case]
        {"refresh": self.refresh, "leave": self.leave, "come back": self.come_back, "log out": self.log_out,
         "game": self.start_game}[what](*people)
        for p in people:
            status = p["http"].get("/me").status_code if p["http"] is not None else 401
            stays = p["kind"] == "account" or what not in ("leave", "log out")
            self.check((status == 200) == stays, f"{' / '.join(case)}: logged in afterwards: {status == 200}")
        self.played[case] += self.seen[case] > before

    def play(self, case, number):
        tag = "".join(chr(ord("a") + int(d)) for d in str(number))   # letters: a suggestion adds a number
        first = len(self.people)
        try:
            (self.play_login_case if case in LOGIN_CASES else self.play_password_case if case in PASSWORD_CASES else self.play_other_case if case in OTHER_CASES
             else self.play_name_case)(case, tag)
        except CaseFailed as e:
            self.check(False, f"{' / '.join(case)}: {e}")
        self.check_invariants(f"after the case {' / '.join(case)}")
        # they go home: the random players keep the stage (their names stay in the database)
        for p in self.people[first:]:
            if p["io"] is not None:
                p["io"].disconnect()
            if p["kind"] == "guest" and p["http"] is not None:
                self.store.end_guest_visits({p["id"]})
        del self.people[first:]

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
        cases = list(enumerate(CASES))
        self.random.shuffle(cases)
        moves = [None] * steps + cases                  # the cases, spread between the random moves
        self.random.shuffle(moves)
        for i, move in enumerate(moves):
            if move is None:
                self.step(i)
            else:
                self.play(move[1], move[0])
        self.check_logins(steps)
        for p in self.people:
            if p["io"] is not None:
                p["io"].disconnect()
        return self.seen, self.problems


def simulate(app, socketio, players=100, steps=1000, seed=1):
    """(the combinations that came up in the random moves, problems found, the cases not played)"""
    import db as store
    import server_state
    with app.app_context():
        sim = Sim(app, socketio, store, server_state, players, seed)
        seen, problems = sim.run(steps)
    return seen, problems, [c for c in CASES if not sim.played[c]]


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--players", type=int, default=100)
    parser.add_argument("--steps", type=int, default=1000)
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
    print(f"{len(CASES) - len(missing)} of {len(CASES)} cases played: {len(NAME_CASES)} names, {len(OWN_CASES)} own name, "
          f"{len(LOGIN_CASES)} log in, "
          f"{len(PASSWORD_CASES)} new password, "
          f"{len(OTHER_CASES)} others; {len(problems)} problems")
    for c in missing:
        print(f"NOT PLAYED: {' / '.join(c)}")
    for p in problems:
        print(f"PROBLEM: {p}")
    sys.exit(1 if problems or missing else 0)


if __name__ == "__main__":
    main()
