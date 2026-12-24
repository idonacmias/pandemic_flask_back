"""Hearing about our own errors: each goes to the log in full, and by email to
ERROR_EMAIL (unset: only the log), through the game's mail settings
(lib/mailer.py).

The email says where and what, with the lines of code, but not the values a
failed save had (names, emails: they stay in the log). The same error is
emailed once an hour, saying how often it came up meanwhile, and at most 10
emails go out a day: the players' emails share the mail service's limit.
"""
import os
import threading
import time
import traceback

from lib import mailer

FRAMES = 12           # lines of code in the email, the innermost


class AlertLimit:
    def __init__(self, again_after=3600, per_day=10, clock=time.monotonic):
        self.again_after, self.per_day, self.clock = again_after, per_day, clock
        self._lock = threading.Lock()
        self._last = {}                   # error -> [when it was emailed, how often it came up since]
        self._sent = []                   # when emails went out, in the last 24 hours

    def take(self, error):
        """May this error be emailed now? None, or (how often it came up
        since its last email, is this the last email for today)."""
        with self._lock:
            now = self.clock()
            self._sent = [t for t in self._sent if now - t < 24 * 3600]
            last = self._last.get(error)
            if len(self._sent) >= self.per_day or (last and now - last[0] < self.again_after):
                if last:
                    last[1] += 1
                return None
            self._last[error] = [now, 0]
            self._sent.append(now)
            return (last[1] if last else 0), len(self._sent) == self.per_day


limit = AlertLimit()


def _short(filename):
    return "/".join(filename.replace(os.sep, "/").split("/")[-2:])


def _in_words(error):
    """Its type and first line. A database error's text goes on with every
    value it was saving: only what the database itself said."""
    said = str(getattr(error, "orig", None) or error).split("\n")[0][:300]
    return f"{type(error).__name__}: {said}"


def _email(where, error, frames, again, last_today):
    lines = [f"Where: {where}", f"What: {_in_words(error)}"]
    cause = error.__cause__ or error.__context__
    if cause is not None:
        lines.append(f"Because of: {_in_words(cause)}")
    if again:
        lines.append(f"It came up {again} more times since the last email about it.")
    lines += ["", "The code (the last line is where it happened):"]
    for f in frames[-FRAMES:]:
        lines += [f"  {_short(f.filename)}:{f.lineno} in {f.name}", f"      {f.line}"]
    lines += ["", "The server's log has all of it. The same error is emailed at most once an hour."]
    if last_today:
        lines.append("This is the last one for today: look in the log for more.")
    return "\n".join(lines)


def report(where, error):
    """An error of ours: write it down, and email it. Never fails itself."""
    try:
        print(f"[error] {where}")
        traceback.print_exception(type(error), error, error.__traceback__)
        to = os.environ.get("ERROR_EMAIL", "").strip()
        if not to:
            return
        frames = traceback.extract_tb(error.__traceback__)
        place = (frames[-1].filename, frames[-1].lineno) if frames else where
        taken = limit.take((type(error).__name__, place))
        if taken:
            mailer.send(to, f"Pandemic error: {type(error).__name__}", _email(where, error, frames, *taken))
    except Exception:
        traceback.print_exc()


def watch_background():
    """Also the errors that end a background task (nobody else would notice)."""
    before = threading.excepthook

    def crashed(args):
        if args.exc_value is None or issubclass(args.exc_type, SystemExit):
            return before(args)
        report("in the background", args.exc_value)
    threading.excepthook = crashed
    print(f"[errors] {'emailed to ERROR_EMAIL' if os.environ.get('ERROR_EMAIL') else 'only in this log (ERROR_EMAIL is not set)'}")
