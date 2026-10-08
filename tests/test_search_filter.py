from models.job import SearchHit
from services.search_filter import filter_hits, title_is_excluded

KW = ("senior", "staff", "principal", "lead", "sr.", "founding")


def test_ported_blacklist_behaviour():
    for t in ["Senior Backend Engineer", "Staff Engineer", "Sr. Developer", "Tech Lead", "Founding Engineer"]:
        assert title_is_excluded(t, KW), t
    assert not title_is_excluded("Backend Engineer", KW)


def test_word_boundaries_improve_on_substring_match():
    assert not title_is_excluded("Engineer at Leading Edge Labs", KW)
    assert not title_is_excluded("Misleading", KW)


def test_filter_hits_reports_reasons():
    hits = [SearchHit(url="https://a.com/1", title="Senior Dev", domain="a.com"),
            SearchHit(url="https://b.com/1", title="Dev", domain="b.com"),
            SearchHit(url="https://spam.com/1", title="Dev", domain="spam.com")]
    kept, dropped = filter_hits(hits, exclude_title_keywords=KW, blocked_domains=["spam.com"])
    assert [h.url for h in kept] == ["https://b.com/1"]
    assert dropped["title_keyword"] == 1 and dropped["blocked_domain"] == 1
    kept, _ = filter_hits(hits, exclude_title_keywords=(), allowed_domains=["b.com"])
    assert [h.domain for h in kept] == ["b.com"]
