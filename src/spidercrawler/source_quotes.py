"""The quotes behind a digest entry, so a reader can check a summary without the whole PDF."""

from spidercrawler.normalize import strip_markup

# The order quotes are listed in, and what a reader sees for each schema field.
LABELS = {
    "summary": "Summary",
    "rule_ids": "Rules",
    "effective_date": "Effective date",
    "affected_parties": "Who it affects",
    "expungement_relevance": "Expungement relevance",
}


def source_quotes(output: dict, flags: list[str]) -> list[tuple[str, str, bool]]:
    """(label, quote, from deleted text) for each claim in an output a person approved.

    The verifier found every one of these quotes in the source. It also flags a quote that
    only matches deleted text, which would otherwise read as part of the new rule.
    """
    found = []
    for name, label in LABELS.items():
        for claim in output.get("claims", []):
            if claim["field"] == name:
                quote = claim["evidence_quote"]
                deleted = f"quote_from_deleted_text: {quote!r}" in flags
                row = (label, strip_markup(quote), deleted)
                if row not in found:
                    found.append(row)
    return found
