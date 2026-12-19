"""One lock for all the shared in-memory state (players, lobbies, games).

The server runs in threading mode, so two socket events can run at the same
time. Every Socket.IO handler takes STATE_LOCK for its whole run (see
serialize_handlers), so a command, its record in the event log and its
broadcast happen as one step, never interleaved with another command. HTTP
routes that read the shared dicts take it too. It is re-entrant, so a handler
may call code that takes it again.

One lock for everything is simple and plenty for a board game server: a
handler takes milliseconds.
"""
import functools
import threading

STATE_LOCK = threading.RLock()


def serialize_handlers(socketio):
    """Make every handler registered with socketio.on(...) from now on run
    under STATE_LOCK, through lib/door.py (what happens when it fails). Call it
    before registering the handlers."""
    from lib import door             # (it needs the state, which needs this module's users)
    original_on = socketio.on

    def on(message, namespace=None):
        register = original_on(message, namespace)

        def decorator(handler):
            @functools.wraps(handler)
            def locked(*args, **kwargs):
                with STATE_LOCK:
                    return door.through(socketio, message, handler, *args, **kwargs)
            register(locked)
            return handler
        return decorator

    socketio.on = on


def locked(fn):
    """Decorator for other code (HTTP routes) that touches the shared state."""
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        with STATE_LOCK:
            return fn(*args, **kwargs)
    return wrapper
