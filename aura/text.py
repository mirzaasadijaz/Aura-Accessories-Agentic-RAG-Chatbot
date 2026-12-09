"""Small text utilities shared by catalog search, keyword retrieval and intent routing."""

from __future__ import annotations

import re

STOPWORDS = frozenset(
    """a an the and or but if then so of to in on at by for with from about into over under within
    is are was were be been being am do does did doing have has had having can could should would will
    shall may might must i me my we our ours you your yours he she it its they them their this that these
    those what which who whom whose when where why how any some all each every no not only own same than too
    very just also please tell show give want need like looking find get know let us im i'm hi hello hey
    there here much many more most other such s t don't dont""".split()
)

_TOKEN_RE = re.compile(r"[a-z0-9]+(?:'[a-z]+)?")


def tokenize(text: str, keep_stopwords: bool = False) -> list[str]:
    tokens = _TOKEN_RE.findall((text or "").lower())
    if keep_stopwords:
        return tokens
    return [t for t in tokens if t not in STOPWORDS and len(t) > 1]


def singular(word: str) -> str:
    """Very small English singularizer, good enough for product vocabulary."""
    word = word.lower()
    if len(word) <= 3 or word.endswith(("ss", "us", "is")):
        return word
    if word.endswith("ies") and len(word) > 4:
        return word[:-3] + "y"
    if word.endswith(("ches", "shes", "xes", "sses")):
        return word[:-2]
    if word.endswith("s"):
        return word[:-1]
    return word
