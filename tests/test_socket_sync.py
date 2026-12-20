"""Live updates over Socket.IO: the full game once, then patches.
Run from back/:  python -m unittest discover tests"""
import json
import os
import tempfile
import unittest
from unittest import mock
from tests.database import test_database, POSTGRES, log_in_as_guest   # noqa: E402

_tmp = tempfile.TemporaryDirectory()
os.environ["DATABASE_URL"] = test_database("sync", _tmp.name)
os.environ["MAIL_MODE"] = "test"           # never real email from the tests (lib/mailer.py)
from app import app, socketio            # noqa: E402  (after DATABASE_URL)
import games                              # noqa: E402
import server_state                       # noqa: E402
from lib.event_store import apply_patch   # noqa: E402
os.environ.pop("DATABASE_URL", None)


def client(name):
    http = app.test_client()
    name = log_in_as_guest(http, name)
    io = socketio.test_client(app, flask_test_client=http)
    io.name = name                        # (the name the server gave: Ann2 when Ann is held)
    return io


class SocketSyncTests(unittest.TestCase):
    def test_patches_rebuild_the_game(self):
        """Whatever the shuffle. How many patches there are and how large they
        get depends on it, so that is checked for one fixed shuffle only."""
        for seed in range(8):
            with self.subTest(seed=seed):
                patches, sizes, full = self.play(seed)
                if seed == 0:
                    self.assertGreater(patches, 10)
                    self.assertLess(max(sizes), full / 2, "a patch was not much smaller than the game")
                    print(f"\npatches: {patches}, average {sum(sizes) // len(sizes)} B, largest {max(sizes)} B "
                          f"(whole game {full} B)")

    def play(self, seed):
        """A few turns; Bob's game, rebuilt from the patches, must be the server's."""
        ann, bob = client("Ann"), client("Bob")
        ann.emit("create_lobby", {"name": "sync", "difficulty": 4, "max_player": 2})
        lobby_id = [m for m in ann.get_received() if m["name"] == "lobby_created"][0]["args"][0]["id"]
        for c in (ann, bob):
            c.emit("join_lobby", {"lobby_id": lobby_id})
        bob.emit("set_ready", {"lobby_id": lobby_id, "ready": True})
        with mock.patch("games.random.randrange", return_value=seed):      # the shuffle
            ann.emit("start_game", {"lobby_id": lobby_id})
        bob.emit("join_game", {"lobby_id": lobby_id})
        by_id = {}
        for c in (ann, bob):
            pid = next(p["id"] for p in server_state.active_games[lobby_id]["game_state"]["players"] if p["name"] == c.name)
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
        expected = games.full_update(server_state.active_games[lobby_id])
        self.assertEqual(game, expected)                        # same game, same version
        return patches, sizes, len(json.dumps(expected))


if __name__ == "__main__":
    unittest.main()
