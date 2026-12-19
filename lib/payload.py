"""What a client sends with a socket event, made safe to look things up with."""

ID_FIELDS = ("lobby_id", "player_id", "as_player")


def clean(data):
    """The payload as a dict (a client may send nothing, or junk), without
    ids that aren't text: a list can't even be looked up in a dict."""
    if not isinstance(data, dict):
        return {}
    return {k: v for k, v in data.items() if k not in ID_FIELDS or isinstance(v, str)}
