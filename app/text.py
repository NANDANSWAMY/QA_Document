"""Small, predictable text tools shared by search and the support check.

Deliberately simple and readable: every rule here can be explained in the walkthrough and
changed in one line. Synonyms are a short, domain-neutral list; extend SYNONYMS to taste.
"""
from __future__ import annotations

import re

TOKEN = re.compile(r"[a-z0-9]+(?:[-'][a-z0-9]+)*")

STOPWORDS = set("""
a about above after again all also am an and any are as at be been before being below between both
but by can could did do does doing down during each else few for from further get gets got had has
have having he her here hers him his how i if in into is it its itself just me might more most must
my need needs no nor not now of off on once only or other our ours out over own per please same
shall she should so some such than that the their them then there these they this those through
to too under until up very was we were what when where which while who whom why will with would
you your yours needed many much tell know long quickly soon often
""".split())

# Words that say what kind of thing is asked about but not which one. They still help ranking,
# but a passage matching only these does not count as support.
GENERIC = set("policy policies procedure procedures company companies rule rules guideline "
              "guidelines staff employee employees organisation organization use using used".split())

# Phrases that only frame the question ("how long", "how many") are removed before matching.
QUESTION_FRAMES = re.compile(
    r"\b(how (long|many|much|often|quickly|soon|fast)|what (is|are|do|does)|is there|are there|"
    r"am i allowed to|can i|do i|should i|what happens)\b")

SYNONYMS = [
    {"home", "remote", "remotely", "wfh"},
    {"keep", "kept", "retain", "retained", "retention", "store", "stored", "hold", "held"},
    {"stolen", "lost", "theft", "steal", "missing"},
    {"laptop", "device", "computer", "notebook", "pc"},
    {"usb", "removable", "thumb", "flash", "drive"},
    {"mfa", "2fa", "multi-factor", "two-factor"},
    {"password", "passphrase", "passcode"},
    {"overseas", "abroad", "international", "outside"},
    {"parental", "maternity", "paternity"},
    {"delete", "deleted", "remove", "removed", "erase"},
    {"report", "notify", "tell", "inform"},
    {"phone", "mobile", "smartphone"},
    {"regularly", "regular", "schedule", "scheduled", "periodically", "routinely"},
    {"notice", "advance", "beforehand", "before"},
    {"owner", "own", "owns", "owned", "responsible"},
    {"replace", "replaced", "refresh", "refreshed", "renew", "upgrade"},
]


def stem(word: str) -> str:
    """A light suffix stripper: enough to match 'backups'/'backup' and 'retained'/'retain'."""
    w = word.lower().strip("'")
    if w.endswith("'s"):
        w = w[:-2]
    if len(w) <= 3:
        return w
    for suffix, repl in (("ies", "y"), ("sses", "ss"), ("ing", ""), ("ed", ""), ("es", "e"), ("s", "")):
        if w.endswith(suffix) and len(w) - len(suffix) >= 3:
            if suffix == "s" and w.endswith(("ss", "us", "is")):
                break
            w = w[: len(w) - len(suffix)] + repl
            break
    return w.rstrip("e") if len(w) > 4 else w


_SYN_INDEX: dict[str, frozenset[str]] = {}
for group in SYNONYMS:
    stems = frozenset(stem(w) for w in group)
    for s in stems:
        _SYN_INDEX[s] = _SYN_INDEX.get(s, frozenset()) | stems


def tokens(text: str) -> list[str]:
    return TOKEN.findall(text.lower())


def stems(text: str) -> set[str]:
    return {stem(t) for t in tokens(text)}


def forms(term_stem: str) -> frozenset[str]:
    """The stem plus its synonyms' stems."""
    return _SYN_INDEX.get(term_stem, frozenset({term_stem}))


def query_terms(question: str) -> list[str]:
    """Stems of the words that carry the question's meaning, in order, without repeats."""
    q = QUESTION_FRAMES.sub(" ", question.lower())
    out: list[str] = []
    for t in tokens(q):
        if t in STOPWORDS or len(t) < 2:
            continue
        s = stem(t)
        if s not in out:
            out.append(s)
    return out


def ranking_words(question: str) -> list[str]:
    """Words used for the full-text search: everything meaningful plus synonyms."""
    words: set[str] = set()
    for t in tokens(question):
        if t in STOPWORDS and t not in ("long",):
            continue
        words.add(t)
        s = stem(t)
        for f in forms(s):
            words.add(f)
    return sorted(w for w in words if len(w) >= 2)

GENERIC_STEMS = {stem(w) for w in GENERIC}
