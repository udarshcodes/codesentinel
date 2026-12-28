"""Conservative comparisons for Maven release advisories.

Maven artifacts may use incompatible version schemes (including historical
timestamp releases). Do not infer that a numerically larger timestamp is a
newer compatible release, or compare different artifact variant suffixes.
"""
import re


def maven_release_key(version):
    if not isinstance(version, str):
        return None
    match = re.fullmatch(r"([0-9]{1,4}(?:\.[0-9]{1,4}){0,3})(?:[-.]([a-z]+))?", version.lower())
    if not match:
        return None
    qualifier = match[2] or ""
    if qualifier in {"final", "ga", "release"}:
        qualifier = ""
    if qualifier not in {"", "jre", "android"}:
        return None
    parts = tuple(map(int, match[1].split(".")))
    return parts + (0,) * (4 - len(parts)), qualifier


def maven_release_comparison(current, candidate):
    """Return True (newer), False (not newer), or None (not comparable)."""
    before, after = maven_release_key(current), maven_release_key(candidate)
    if before is None or after is None or before[1] != after[1]:
        return None
    return after[0] > before[0]
