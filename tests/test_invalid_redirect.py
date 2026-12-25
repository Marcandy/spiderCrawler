"""Malformed locations must not interrupt other sources."""

import pytest
from test_fetcher import PAGE, make_fetcher, redirect

from spidercrawler.fetcher import FetchError, RobotsDisallowedError


@pytest.mark.parametrize(
    "target", ["https://[broken/", "https://example.org:99999/", " ", "ftp://example.org/file"]
)
@pytest.mark.parametrize("robots", [True, False])
def test_unusable_redirect(target, robots):
    url = "https://www.pacourts.us/robots.txt" if robots else PAGE
    fetcher, seen, _ = make_fetcher({url: redirect(target)})
    with pytest.raises(RobotsDisallowedError if robots else FetchError):
        fetcher.get(PAGE)
    assert len(seen) == (1 if robots else 2)
