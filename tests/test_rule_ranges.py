"""Searching by rule number must find items that cite the rule inside a range, however typed."""

import pytest
from test_retrieval import CONFIG, SOURCES, add_item
from typer.testing import CliRunner

from spidercrawler import retrieval
from spidercrawler.cli import app
from spidercrawler.records import Item, RecordStore
from spidercrawler.retrieval import canonical_rule_filter, open_index, related_items
from spidercrawler.tools import Toolbox

P = "Pa.R.Crim.P. "
RANGE = "item-synthetic-range"


@pytest.fixture
def ranged(tmp_path):
    store = RecordStore(tmp_path / "data")
    add_item(store, "range", "Proposed New Pa.Rs.Crim.P. 520.1-.19 on synthetic bail")
    add_item(store, "other", "Proposed Amendment of Pa.R.Crim.P. 5205")
    add_item(store, "civil", "Proposed Amendment of Pa.R.Civ.P. 520.1-520.19")
    return store


@pytest.mark.parametrize("typed", ["520.5", "rule 520.5", "pa.r.crim.p. 520.5", "520.1-520.19"])
def test_search_command_finds_the_range(ranged, typed):
    args = ["search", "", "--rule", typed, "--data-dir", str(ranged.root)]
    out = CliRunner().invoke(app, args).output
    assert RANGE in out and "synthetic-other" not in out and "synthetic-civil" not in out


def test_the_mcp_search_tool_finds_the_range(ranged):
    chunks = Toolbox(ranged, CONFIG).search_rules("", rule_id="520.19")["chunks"]
    assert [c["item_id"] for c in chunks] == [RANGE]
    assert Toolbox(ranged, CONFIG).search_rules("", rule_id="520.20")["chunks"] == []


def test_related_items_lists_exact_matches_before_ranges_and_says_which(ranged):
    add_item(ranged, "same", "Proposed Amendment of Pa.R.Crim.P. 520.5 on synthetic fees")
    adopted = add_item(
        ranged,
        "adopted",
        "Order on synthetic bail amending Pa.R.Crim.P. 520.5",
        "approved",
        "run-2",
    )
    items = {i.id: i for i in ranged.iter(Item)}
    links = related_items(adopted, open_index(ranged, SOURCES), items, SOURCES)
    assert [(link.item_id, link.reason) for link in links[:2]] == [
        ("item-synthetic-same", f"same rule id: {P}520.5"),
        (RANGE, f"overlapping rules: {P}520.1-520.19"),
    ]


@pytest.mark.parametrize(
    ("a", "b", "expected"),
    [
        ("520-529", "525", True),
        ("520-529", "529", True),
        ("520-529", "530", False),
        ("520-529", "5250", False),
        ("520-529", "525.1", False),  # a different depth is a different rule
        ("520.1-520.19", "520.2", True),
        ("520.1-520.19", "520", False),
        ("520.1-520.19", "520.15-520.30", True),
        ("1910.16-4", "1910.16-4", True),  # one rule whose number has a hyphen
        ("1910.16-4", "1910.16", False),
        ("1910.16-4", "1910.16-5", False),
        ("632", "6320", False),
    ],
)
def test_overlap_is_by_whole_number(a, b, expected):
    assert retrieval.overlaps(P + a, P + b) is expected
    assert retrieval.overlaps(P + b, P + a) is expected


@pytest.mark.parametrize(
    ("typed", "canonical"),
    [
        ("RULE 632", "Pa.R.Crim.P. 632"),
        ("632(A)", "Pa.R.Crim.P. 632"),
        ("Pa.R.Crim.P 632", "Pa.R.Crim.P. 632"),
        ("pa r j a 1901", "Pa.R.J.A. 1901"),
        ("Pa.R.C.P. 1910.16-4", "Pa.R.Civ.P. 1910.16-4"),
        ("520.1-.19", "Pa.R.Crim.P. 520.1-520.19"),
        ("bail", "bail"),
    ],
)
def test_typed_rule_ids(typed, canonical):
    assert canonical_rule_filter(typed) == canonical
