"""Turn literal rule citations and dates into canonical values (deterministic, no LLM)."""

import re
from datetime import date

from spidercrawler.normalize import normalize
from spidercrawler.schema import Canonical, ChangeSummary

# Spellings seen on the committee pages, mapped to one canonical prefix.
_PREFIX_ALIASES = {
    "Pa.Crim.P.": "Pa.R.Crim.P.",  # typo on the criminal committee page
    "Pa.R.C.P.": "Pa.R.Civ.P.",
    "Pa.R.C.P.M.D.J.": "Pa.R.Civ.P.M.D.J.",
}
# Statutes and reporters also start "Pa.": "42 Pa.C.S. 4127" and "56 Pa.B. 1697" are not rules.
_NOT_RULES = r"(?:C\.\s?S|B\.|Code\b|Super\b|Cmwlth\b|D\.)"
_PREFIX = rf"Pa\.(?!\s?{_NOT_RULES})\s?(?:Rs?\.)?(?:\s?(?!Nos?\.)[A-Z][A-Za-z]*\.)+"
_RULE_WORD = r"\b[Rr]ules?\b"
# Rule sets the court also cites by name: "Pennsylvania Rule of Criminal Procedure 632".
_NAMED_SETS = {
    "criminal procedure": "Pa.R.Crim.P.",
    "civil procedure": "Pa.R.Civ.P.",
    "appellate procedure": "Pa.R.A.P.",
    "juvenile court procedure": "Pa.R.J.C.P.",
    "judicial administration": "Pa.R.J.A.",
    "evidence": "Pa.R.E.",
}
_NAMED = (
    r"\bRules?\s+of\s+(?P<set>(?i:"
    + "|".join(name.replace(" ", r"\s+") for name in _NAMED_SETS)
    + r"))\b"
)
# The word before a named set can make it another court's: "Federal Rule of Evidence 803".
# These capitalized words do not; after any other the citation is left unread.
_WORD_BEFORE = re.compile(r"([A-Za-z][\w.']*)\s+$")
_OTHER_COURTS = {"federal", "local", "county"}  # also when written in lower case
_NEUTRAL_WORDS = {
    "pennsylvania",
    "pennsylvania's",
    "pa.",
    "the",
    "of",
    "to",
    "and",
    "in",
    "under",
    "new",
    "current",
    "former",
    "proposed",
    "amended",
}
_NUM = r"\d+(?:\.\d+)*(?:\s?-\s?\.?\d+(?:\.\d+)*)?"
_SEP = r"\s*(?:,\s*(?:(?i:and)\s+|&\s*)?|(?i:and)\s+|&\s*)"
# A subdivision or heading after a number: "550 (Pleas of Guilty) and 590". One that holds a
# citation of its own, "600 (see Rule 590)", is left for the next match.
_ASIDE = r"(?:\s?\((?![^()]*(?:[Rr]ule|Pa\.))[^()]{0,200}\))*"
# "Rule 790, 18 Pa.C.S. § 9122": a statute title or reporter volume, not another rule.
_NEXT_NUM = (
    rf"{_NUM}(?![\d.]*\d)(?!\s+(?:Pa\.\s?{_NOT_RULES}|Pa\.\s\d|U\.\s?S|A\.\s?[23]d|S\.\s?Ct))"
)
_CITATION = re.compile(
    rf"(?P<prefix>{_PREFIX}|{_NAMED}|{_RULE_WORD})\s*(?:Nos?\.\s*)?"
    rf"(?P<nums>{_NUM}(?:{_ASIDE}{_SEP}{_NEXT_NUM})*)"
)
_ONE_NUM = re.compile(_NUM)
_ASIDES = re.compile(r"\([^()]*\)")

_MONTHS = {
    m: i
    for i, names in enumerate(
        [
            ("jan", "january"),
            ("feb", "february"),
            ("mar", "march"),
            ("apr", "april"),
            ("may",),
            ("jun", "june"),
            ("jul", "july"),
            ("aug", "august"),
            ("sep", "sept", "september"),
            ("oct", "october"),
            ("nov", "november"),
            ("dec", "december"),
        ],
        start=1,
    )
    for m in names
}
_WORD_DATE = re.compile(r"\b([A-Za-z]{3,9})\.?\s+(\d{1,2}),?\s+(\d{4})\b")
_NUMERIC_DATE = re.compile(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b")


def canonical_prefix(prefix: str) -> str:
    compact = re.sub(r"\s+", "", prefix).replace("Pa.Rs.", "Pa.R.")
    return _PREFIX_ALIASES.get(compact, compact)


def _another_courts(before: str) -> bool:
    """Whether the word just before a named rule set may name another jurisdiction."""
    match = _WORD_BEFORE.search(before)
    if match is None:
        return False
    word = match.group(1)
    if word.lower() in _NEUTRAL_WORDS:
        return False
    return word[0].isupper() or word.lower() in _OTHER_COURTS


def rule_ids(text: str, default_prefix: str) -> list[str]:
    """All rule citations in `text`, canonical and deduplicated, in order of appearance.

    A bare "Rule 632" takes `default_prefix` (the committee's own rule set). A rule set
    cited by name takes that set's prefix, unless it may be another court's. Ranges such as
    "520-529" are kept as one id; both sides of any comparison use this same function.
    """
    found: list[str] = []
    text = normalize(text)
    for match in _CITATION.finditer(text):
        raw = match.group("prefix")
        if named := match.group("set"):
            if _another_courts(text[max(0, match.start() - 40) : match.start()]):
                continue
            prefix = _NAMED_SETS[" ".join(named.lower().split())]
        elif re.fullmatch(_RULE_WORD, raw):
            prefix = default_prefix
        else:
            prefix = canonical_prefix(raw)
        for num in _ONE_NUM.findall(_ASIDES.sub(" ", match.group("nums"))):
            rule = f"{prefix} {_expand_range(re.sub(r'\s+', '', num))}"
            if rule not in found:
                found.append(rule)
    return found


def _expand_range(num: str) -> str:
    """'520.1-.19' (shorthand on the site) -> '520.1-520.19', so both spellings match."""
    start, sep, end = num.partition("-")
    if sep and end.startswith("."):
        return f"{start}-{start.split('.')[0]}{end}"
    return num


def parse_date(text: str | None) -> date | None:
    """A single calendar date in `text`, or None (relative, missing, or ambiguous)."""
    if not text:
        return None
    dates: set[date] = set()
    for month, day, year in _WORD_DATE.findall(text):
        if (m := _MONTHS.get(month.lower())) is not None:
            dates |= _safe_date(int(year), m, int(day))
    for month, day, year in _NUMERIC_DATE.findall(text):
        dates |= _safe_date(int(year), int(month), int(day))
    return dates.pop() if len(dates) == 1 else None


def _safe_date(year: int, month: int, day: int) -> set[date]:
    try:
        return {date(year, month, day)}
    except ValueError:
        return set()


def canonicalize(summary: ChangeSummary, default_prefix: str) -> Canonical:
    ids: list[str] = []
    for literal in summary.rule_ids:
        for rule in rule_ids(literal, default_prefix) or [literal.strip()]:
            if rule not in ids:
                ids.append(rule)
    return Canonical(rule_ids=ids, effective_date=parse_date(summary.effective_date_text))
