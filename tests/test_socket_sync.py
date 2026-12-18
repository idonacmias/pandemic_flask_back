"""Live updates over Socket.IO: the full game once, then patches.
Run from back/:  python -m unittest discover tests"""
import json
import os
import tempfile
import unittest
from tests.database import test_database, POSTGRES   # noqa: E402

_tmp = tempfile.TemporaryDirectory()
os.environ["DATABASE_URL"] = test_database("sync", _tmp.name)
os.environ.setdefault("SMTP_USER", "")      # never real email from the tests (see lib/mailer.py)
from app import app, socketio            # noqa: E402  (after DATABASE_URL)
import games                              # noqa: E402
import server_state                       # noqa: E402
from lib.event_store import apply_patch   # noqa: E402
os.environ.pop("DATABASE_URL", None)


def client(name):
    http = app.test_client()
    http.post("/login", json={"name": name})
    return socketio.test_client(app, flask_test_client=http)


class SocketSyncTests(unittest.TestCase):
    def test_patches_rebuild_the_game(self):
        ann, bob = client("Ann"), client("Bob")
        ann.emit("create_lobby", {"name": "sync", "difficulty": 4, "max_player": 2})
        lobby_id = [m for m in ann.get_received() if m["name"] == "lobby_created"][0]["args"][0]["id"]
        for c in (ann, bob):
            c.emit("join_lobby", {"lobby_id": lobby_id})
        bob.emit("set_ready", {"lobby_id": lobby_id, "ready": True})
        ann.emit("start_game", {"lobby_id": lobby_id})
        bob.emit("join_game", {"lobby_id": lobby_id})
        by_id = {}
        for c, name in ((ann, "Ann"), (bob, "Bob")):
            pid = next(p["id"] for p in server_state.active_games[lobby_id]["game_state"]["players"] if p["name"] == name)
            by_id[pid] = c

        def S():                              # re-read: an undo replaces the state object
            return server_state.active_games[lobby_id]["game_state"]

        for _ in range(4):                    # a few turns: moves, an undo, draws, infections
            if S()["status"] != "playing":
                break
            cur = S()["players"][S()["current_player"]]
            c = by_id[cur["id"]]
            for event in ("move_player", "undo", "move_player"):
                city = S()["cities"][S()["players"][S()["current_player"]]["city"]]["routes"][0]
                c.emit(event, {"lobby_id": lobby_id, "city": city})
            c.emit("pass_turn", {"lobby_id": lobby_id})
            while S()["phase"] == "discard":
                p = next(p for p in S()["players"] if p["id"] == S()["pending_discard"])
                by_id[p["id"]].emit("discard_card", {"lobby_id": lobby_id, "card": p["hand"][0]["name"]})
            if S()["phase"] == "epidemic_pause":
                c.emit("continue_drawing", {"lobby_id": lobby_id})
            if S()["phase"] == "infect":
                c.emit("infect_cities", {"lobby_id": lobby_id})

        game, patches, sizes = None, 0, []
        for m in bob.get_received():
            if m["name"] == "game_update":
                game = m["args"][0]
            elif m["name"] == "game_patch":
                p = m["args"][0]
                self.assertEqual(p["base"], game["version"], "a patch was skipped")
                game = {**apply_patch(game, p["changes"]), "version": p["version"]}
                patches += 1
                sizes.append(len(json.dumps(p)))
        self.assertGreater(patches, 10)
        expected = games.full_update(server_state.active_games[lobby_id])
        self.assertEqual(game, expected)                        # same game, same version
        full = len(json.dumps(expected))
        self.assertLess(max(sizes), full / 2, "a patch was not much smaller than the game")
        print(f"\npatches: {patches}, average {sum(sizes) // len(sizes)} B, largest {max(sizes)} B "
              f"(whole game {full} B)")


if __name__ == "__main__":
    unittest.main()
