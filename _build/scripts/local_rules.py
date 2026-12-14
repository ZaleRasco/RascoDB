"""Site-specific rules that stay out of version control.

Some build rules name private things: folders belonging to particular people, publishers whose
material is excluded, the source account, and values read by hand from copyrighted pages. They
live in `_build/local_rules.json`, which is git-ignored. This module loads that file and gives
the scripts neutral defaults when it is absent, so a public clone still runs, just without
those rules.
"""
import json
import os

PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "local_rules.json")
NEVER = r"(?!x)x"   # a regex that matches nothing, for empty pattern lists

try:
    with open(PATH, encoding="utf-8") as f:
        RULES = json.load(f)
except FileNotFoundError:
    RULES = {}


def get(key, default):
    return RULES.get(key, default)


def alternation(key, prefix=""):
    """Join a list of regex fragments into one alternation; matches nothing if the list is empty."""
    parts = get(key, [])
    return prefix + "(" + "|".join(parts) + ")" if parts else NEVER
