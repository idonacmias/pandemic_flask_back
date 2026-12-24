"""Player names: how a name is kept, and when two are the same name.

Two names that look the same are the same, so that nobody can pass for
someone else: capitals, spaces, accents typed in two ways, wide or decorated
letters, and the letters of other alphabets that look like English ones (a
Russian "а" in "Dana"). Characters nobody can see are taken out of a name.

(Not covered: English letters and digits that look alike, l and I, O and 0:
too many real names differ only by them.)"""
import unicodedata

# Seen by nobody, but letters or signs for Unicode (the others: categories Cf, Cc, Co)
INVISIBLE = {0x034F, 0x115F, 0x1160, 0x17B4, 0x17B5, 0x180B, 0x180C, 0x180D, 0x180F, 0x2800, 0x3164, 0xFFA0,
             *range(0xFE00, 0xFE10), *range(0xE0100, 0xE01F0)}


def _pairs(theirs, ours):
    assert len(theirs) == len(ours)
    return dict(zip(map(ord, theirs), ours))


# After casefold(), so small letters: also those of which only the capital
# looks like an English one (Russian "н": Н, H). Written as codes: in the
# letters themselves nobody could see a mistake.
LOOKALIKES = {
    # Russian and its neighbours: а в е к м н о р с т у х, ѕ і ј һ ԁ ԛ ԝ ӏ ү ѵ
    **_pairs("\u0430\u0432\u0435\u043a\u043c\u043d\u043e\u0440\u0441\u0442\u0443\u0445", "abekmhopctyx"),
    **_pairs("\u0455\u0456\u0458\u04bb\u0501\u051b\u051d\u04cf\u04af\u0475", "sijhdqwlyv"),
    # Greek: α β ε ζ η ι κ μ ν ο ρ τ υ χ, ϳ
    **_pairs("\u03b1\u03b2\u03b5\u03b6\u03b7\u03b9\u03ba\u03bc\u03bd\u03bf\u03c1\u03c4\u03c5\u03c7\u03f3", "abezhikmnoptyxj"),
    # Armenian: օ ս հ ո ց զ
    **_pairs("\u0585\u057d\u0570\u0578\u0581\u0566", "ouhngq"),
    # Cherokee (casefold makes them capitals): a b c e g h j k l m p r s t v w z
    **_pairs("\u13aa\u13f4\u13df\u13ac\u13c0\u13bb\u13ab\u13e6\u13de\u13b7\u13e2\u13a1\u13da\u13a2\u13d9\u13b3\u13c3",
             "abceghjklmprstvwz"),
    # Latin letters of other languages and of phonetics: ı ɑ ɡ ɩ, and small capitals
    **_pairs("\u0131\u0251\u0261\u0269", "iagi"),
    **_pairs("\u1d00\u0299\u1d04\u1d05\u1d07\u0262\u029c\u026a\u1d0a\u1d0b\u029f\u1d0d\u0274\u1d0f\u1d18\u0280\ua731\u1d1b"
             "\u1d1c\u1d20\u1d21\u028f\u1d22", "abcdeghijklmnoprstuvwyz"),
}


def clean(name):
    """The name as it is kept and shown."""
    seen = "".join(c for c in name or "" if c.isspace()
                   or not (ord(c) in INVISIBLE or unicodedata.category(c) in ("Cf", "Cc", "Co")))
    return unicodedata.normalize("NFC", " ".join(seen.split()))


def key(name):
    """The same for two names that look the same."""
    # (NFKD: plain letters for the wide and decorated ones, and accents on their own)
    plain = unicodedata.normalize("NFKD", unicodedata.normalize("NFKD", clean(name)).casefold())
    return " ".join(plain.translate(LOOKALIKES).split())
