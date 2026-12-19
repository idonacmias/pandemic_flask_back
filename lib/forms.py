"""What a client sends, as a checked dataclass. Each kind of message is a
dataclass whose fields say what it may hold; read() makes one from the
message and saved() gives what to store. Add a field to the class and it is
accepted, used and saved; anything the class doesn't have doesn't exist.

    @dataclass
    class SetReady:
        ready: bool = False

Kinds of fields:
  str | None        a name or an id: at most TEXT_MAX printable characters
                    ("" counts as nothing: None)
  ... = free_text() what a person types: longer, any characters
  bool, int | None  (numbers may come as text: "4")
  list[str] | None  at most LIST_MAX names
"""
from dataclasses import asdict, field, fields
from typing import get_type_hints

TEXT_MAX = 100        # characters (the longest, an id, has 36)
LIST_MAX = 20         # names in a list (a hand, the Forecast cards)
NUMBER_MAX = 10 ** 9


class BadForm(ValueError):
    """A message that can't be what it should be; the text is for the player."""


def free_text(longest=500):
    """(The code that uses it checks the real limit, with its own message.)"""
    return field(default=None, metadata={"free": True, "longest": longest})


def _text(name, value, free=False, longest=TEXT_MAX):
    if value is None or (value == "" and not free):
        return None
    if not isinstance(value, str):
        raise BadForm(f"{name}: expected text")
    if longest is not None and len(value) > longest:
        raise BadForm("That is too much text")
    # (a zero character or half a character: no database or email takes them)
    if "\0" in value or any("\ud800" <= c <= "\udfff" for c in value) or not (free or value.isprintable()):
        raise BadForm(f"{name}: expected text")
    return value


def _texts(name, value):
    if not value:
        return None
    if not isinstance(value, list) or not all(isinstance(x, str) for x in value):
        raise BadForm(f"{name}: expected a list of names")
    if len(value) > LIST_MAX:
        raise BadForm("That is too much text")
    return [_text(name, x) or "" for x in value]


def _yes_or_no(name, value):
    if value is None or value in (0, 1):            # (True and False too)
        return bool(value)
    raise BadForm(f"{name}: expected yes or no")


def _number(name, value):
    if value is None or value == "":
        return None
    if isinstance(value, str) and len(value) <= 10 and value.strip().isdecimal():
        value = int(value)
    if not isinstance(value, int) or isinstance(value, bool) or abs(value) > NUMBER_MAX:
        raise BadForm(f"{name}: expected a number")
    return value


READERS = {str | None: _text, list[str] | None: _texts, bool: _yes_or_no, int | None: _number}


def read(form, data):
    """The message `data` as a `form` (a dataclass). BadForm if a field can't be
    what it should; fields the form doesn't have are left out."""
    if not isinstance(data, dict):
        raise BadForm("That message can't be read")
    kinds = get_type_hints(form)
    return form(**{f.name: READERS[kinds[f.name]](f.name, data[f.name], **f.metadata)
                   for f in fields(form) if f.name in data})


def saved(message):
    """What to store of it: its fields that hold something."""
    return {k: v for k, v in asdict(message).items() if v is not None}
