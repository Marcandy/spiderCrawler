"""Where each claim's quote sits in the source, so a reviewer can read it in context.

The verifier proves that a quote exists. Only a person can tell whether it supports the claim,
and that takes the surrounding text. Matching here is the verifier's own (`for_matching`),
with a map back to the stored text. If the two ever disagree, nothing is marked: a mark on
the wrong words would be worse than none.
"""

from dataclasses import dataclass
from itertools import pairwise

from spidercrawler.normalize import ADD_CLOSE, ADD_OPEN, for_matching


@dataclass(frozen=True)
class ClaimEvidence:
    field: str
    value: str
    quote: str
    anchor: str | None  # id of the marked place; None when it is not in the source
    places: int  # how many times the quote appears; only the first is marked


@dataclass(frozen=True)
class Segment:
    text: str
    marked: bool
    anchors: tuple[str, ...] = ()


def _letter(char: str) -> bool:
    return char.isascii() and char.isalpha()


def fold(text: str) -> tuple[str, list[int]] | None:
    """`for_matching(text)` with the index in `text` of every character, or None if the
    text cannot be mapped (it was not stored in normalized form)."""
    kept: list[int] = []
    i = 0
    while i < len(text):
        if text.startswith((ADD_OPEN, ADD_CLOSE), i):
            i += len(ADD_OPEN)
            continue
        kept.append(i)
        i += 1
    kept = [
        at
        for n, at in enumerate(kept)
        if not (
            text[at] == "-"
            and 0 < n < len(kept) - 1
            and _letter(text[kept[n - 1]])
            and _letter(text[kept[n + 1]])
        )
    ]
    chars: list[str] = []
    index: list[int] = []
    for at in kept:
        if text[at].isspace():
            if chars and chars[-1] != " ":
                chars.append(" ")
                index.append(at)
            continue
        for folded in text[at].casefold():  # one character can fold to two
            chars.append(folded)
            index.append(at)
    if chars and chars[-1] == " ":
        chars.pop()
        index.pop()
    result = "".join(chars)
    return (result, index) if result == for_matching(text) else None


def locate(claims: list[dict], source: str) -> tuple[list[ClaimEvidence], list[Segment]]:
    """Each claim with its place in `source`, and `source` cut into marked and plain parts.

    Joining the segments' text always gives `source` back unchanged.
    """
    plain = for_matching(source)
    mapped = fold(source)
    found: list[ClaimEvidence] = []
    spans: list[tuple[int, int, str]] = []
    for number, claim in enumerate(claims, start=1):
        quote = for_matching(claim["evidence_quote"])
        places = plain.count(quote) if quote else 0
        anchor = None
        if places and mapped is not None:
            _, index = mapped
            start = plain.index(quote)
            anchor = f"quote-{number}"
            spans.append((index[start], index[start + len(quote) - 1] + 1, anchor))
        found.append(
            ClaimEvidence(claim["field"], claim["value"], claim["evidence_quote"], anchor, places)
        )
    cuts = sorted({0, len(source), *(p for start, end, _ in spans for p in (start, end))})
    segments = [
        Segment(
            source[a:b],
            any(start <= a and b <= end for start, end, _ in spans),
            tuple(anchor for start, _, anchor in spans if start == a),
        )
        for a, b in pairwise(cuts)
    ]
    return found, segments
