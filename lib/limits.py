"""How often something may happen: wrong passwords (routes.py), and how much
one person can make. Everything made here is saved, so without a limit one
person could fill the database, or everybody's list of rooms:

  new guests and accounts   NEW_PLAYERS an hour from one internet address
  new rooms (rematches too) ROOMS an hour for a player, ROOMS_PER_ADDRESS for an address
  rooms waiting             ROOMS_WAITING at once for a player
  moves and undos           MOVES an hour for a player (a long game has a few hundred)

Kept in memory: a restart starts the counts again."""
import os
import threading
import time


class FailureLimit:
    """At most `tries` per key (an address, a player...) in `window` seconds;
    then the key waits until the oldest is old enough. Made for wrong
    passwords (routes.py), hence "failures"; below it counts what is made."""

    def __init__(self, tries=5, window=300):
        self.tries, self.window, self.failures = tries, window, {}
        self._lock = threading.RLock()
        self._swept = time.monotonic()

    def _recent(self, key):
        now = time.monotonic()
        recent = [t for t in self.failures.get(key, []) if now - t < self.window]
        if recent:
            self.failures[key] = recent
        else:
            self.failures.pop(key, None)      # (only keys with recent failures are kept)
        return recent

    def failed(self, key):
        with self._lock:
            now = time.monotonic()
            if now - self._swept >= self.window:         # also the keys that never come again
                self._swept = now
                for old in list(self.failures):
                    self._recent(old)
            self.failures[key] = self._recent(key) + [now]

    def blocked(self, key):
        with self._lock:
            return len(self._recent(key)) >= self.tries

    def take(self, key):
        """Count a try before it is checked, so that many at the same moment
        can't slip through: False if the key must wait. If the try turns out
        fine: give_back."""
        with self._lock:
            if self.blocked(key):
                return False
            self.failed(key)
            return True

    def give_back(self, key):
        with self._lock:
            recent = self._recent(key)
            if recent:
                recent.pop()
            if not recent:
                self.failures.pop(key, None)


HOUR = 3600
NEW_PLAYERS = 30
ROOMS = 10
ROOMS_PER_ADDRESS = 20
ROOMS_WAITING = 3
MOVES = 1000

new_players = FailureLimit(int(os.environ.get("NEW_PLAYERS_PER_HOUR") or NEW_PLAYERS), HOUR)
player_rooms = FailureLimit(ROOMS, HOUR)
address_rooms = FailureLimit(int(os.environ.get("ROOMS_PER_HOUR") or ROOMS_PER_ADDRESS), HOUR)
moves = FailureLimit(MOVES, HOUR)

TOO_MANY_PLAYERS = "Too many new players from your internet connection: try again in an hour"
TOO_MANY_ROOMS = "Too many new rooms: try again in an hour"
TOO_MANY_WAITING = "You have too many rooms waiting: start or leave one first"
TOO_MANY_MOVES = "Too many moves: take a break, then go on"


def take_room(player_id, address, waiting):
    """Count a new room of this player, who has `waiting` rooms that haven't
    started: None, or why there can't be one more."""
    if waiting >= ROOMS_WAITING:
        return TOO_MANY_WAITING
    if not player_rooms.take(player_id):
        return TOO_MANY_ROOMS
    if not address_rooms.take(address):
        player_rooms.give_back(player_id)
        return TOO_MANY_ROOMS
    return None


def clear():
    """For the tests."""
    for limit in (new_players, player_rooms, address_rooms, moves):
        limit.failures.clear()
