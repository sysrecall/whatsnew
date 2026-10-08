"""URL validation / normalization and the identity keys used for deduplication.

Three layers of dedup exist in the system:

1. **URL identity** - ``normalize_url`` -> ``job_id`` (this module). Same page reached via
   different tracking parameters / fragments / trailing slashes => same ``job_id``.
2. **Content identity** - ``content_hash``. Identical posting text under different URLs is
   evaluated once; later copies reuse the evaluation (no extra Gemini call).
3. **Posting identity** - ``dedupe_key(company, title)``. Detected after evaluation; flags
   likely cross-source duplicates and suppresses a second phone notification.
"""

from __future__ import annotations

import hashlib
import ipaddress
import re
import unicodedata
from urllib.parse import parse_qsl, quote, unquote, urlencode, urlsplit, urlunsplit

from core.errors import InvalidUrlError

MAX_URL_LENGTH = 2048

# Parameters that never change which page you get. Deliberately conservative:
# job-identifying params (gh_jid, jk, jobId, id, requisition ids...) are NOT listed.
TRACKING_PARAMS = frozenset(
    {
        "gclid", "gclsrc", "dclid", "fbclid", "msclkid", "igshid", "yclid", "twclid", "ttclid",
        "mc_cid", "mc_eid", "_hsenc", "_hsmi", "hsctatracking", "mkt_tok", "vero_id",
        "ref", "refid", "referrer", "referral", "ref_src", "source", "src", "trk", "trkinfo",
        "trackingid", "tracking_id", "lipi", "licu", "eboo", "ebp", "gh_src", "lever-source",
        "lever-origin", "lever_source", "utm", "campaign", "cmpid", "cid", "sid", "spm",
        "sessionid", "session_id", "fromsearch", "searchid", "origin", "vjk", "from",
    }
)
TRACKING_PREFIXES = ("utm_", "pk_", "mtm_", "hsa_", "ga_", "oly_", "vero_", "_ga", "__s")

_BLOCKED_HOST_SUFFIXES = (".local", ".localhost", ".internal", ".lan", ".home", ".corp", ".intranet")


def _is_tracking(key: str) -> bool:
    k = key.lower()
    return k in TRACKING_PARAMS or k.startswith(TRACKING_PREFIXES)


def validate_job_url(url: str) -> str:
    """Return the stripped URL or raise ``InvalidUrlError``.

    Guards against: non-http(s) schemes, credentials in the URL, non-default ports,
    localhost / private / link-local / metadata IPs, single-label hosts and internal
    TLDs. (Firecrawl fetches from its own network, but we never even *ask* it to.)
    """
    if not isinstance(url, str):
        raise InvalidUrlError("URL must be a string")
    url = url.strip()
    if not url:
        raise InvalidUrlError("empty URL")
    if len(url) > MAX_URL_LENGTH:
        raise InvalidUrlError(f"URL longer than {MAX_URL_LENGTH} characters")
    if any(ord(c) < 33 or ord(c) == 127 for c in url):
        raise InvalidUrlError("URL contains whitespace or control characters")

    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError as exc:
        raise InvalidUrlError(f"unparseable URL: {exc}") from exc

    if parts.scheme.lower() not in {"http", "https"}:
        raise InvalidUrlError(f"unsupported scheme {parts.scheme!r}")
    if parts.username or parts.password:
        raise InvalidUrlError("URLs with embedded credentials are not allowed")
    host = (parts.hostname or "").lower().rstrip(".")
    if not host:
        raise InvalidUrlError("URL has no host")
    if port not in (None, 80, 443):
        raise InvalidUrlError(f"non-standard port {port}")

    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is not None:
        if not ip.is_global:
            raise InvalidUrlError(f"non-public IP address {host}")
    else:
        if "." not in host or host == "localhost" or host.endswith(_BLOCKED_HOST_SUFFIXES):
            raise InvalidUrlError(f"non-public host {host!r}")
    return url


def _normalize_host(host: str, strip_www: bool) -> str:
    host = host.lower().rstrip(".")
    try:
        host = host.encode("idna").decode("ascii")
    except UnicodeError:
        pass
    if strip_www and host.startswith("www.") and host.count(".") >= 2:
        host = host[4:]
    return host


def _normalize_path(path: str) -> str:
    path = re.sub(r"/{2,}", "/", path or "/")
    # Normalise percent-encoding: decode then re-encode with a stable safe set.
    path = quote(unquote(path), safe="/:@!$&'()*+,;=-._~")
    if len(path) > 1 and path.endswith("/"):
        path = path.rstrip("/") or "/"
    return path


def clean_url(url: str) -> str:
    """Remove fragment + tracking params but keep the host as given (safe to fetch)."""
    return _build(url, strip_www=False)


def normalize_url(url: str) -> str:
    """Canonical identity form of a URL (also drops ``www.``). Validates first."""
    return _build(validate_job_url(url), strip_www=True)


def _build(url: str, *, strip_www: bool) -> str:
    parts = urlsplit(url.strip())
    scheme = "https"  # http/https variants of a job page are the same job
    host = _normalize_host(parts.hostname or "", strip_www)
    query = sorted(
        (k, v) for k, v in parse_qsl(parts.query, keep_blank_values=False) if not _is_tracking(k)
    )
    return urlunsplit((scheme, host, _normalize_path(parts.path), urlencode(query), ""))


def make_job_id(normalized_url: str) -> str:
    """Deterministic correlation id: the same job always gets the same id in every stage."""
    return hashlib.sha256(normalized_url.encode("utf-8")).hexdigest()[:32]


def url_domain(url: str) -> str:
    host = (urlsplit(url).hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


# ------------------------------------------------------------ content + posting identity
_WS = re.compile(r"\s+")


def content_hash(text: str) -> str:
    """Whitespace/case-insensitive hash of the posting text."""
    normalized = _WS.sub(" ", text).strip().lower()
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


_COMPANY_SUFFIXES = re.compile(
    r"\b(inc|incorporated|llc|ltd|limited|corp|corporation|co|company|gmbh|plc|sa|bv|ag)\b\.?", re.I
)
_TITLE_NOISE = re.compile(
    r"\(.*?\)|\[.*?\]|\b(remote|hybrid|onsite|on-site|us|usa|united states|full[- ]time|part[- ]time|"
    r"contract|m/f/d|f/m/d|w/m/d)\b",
    re.I,
)


def _fold(text: str) -> str:
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    return text.lower()


def normalize_company(company: str | None) -> str:
    if not company:
        return ""
    c = _COMPANY_SUFFIXES.sub(" ", _fold(company))
    return _WS.sub(" ", re.sub(r"[^a-z0-9 ]+", " ", c)).strip()


def normalize_title(title: str | None) -> str:
    if not title:
        return ""
    t = _TITLE_NOISE.sub(" ", _fold(title))
    t = re.sub(r"\bsr\b\.?", "senior", t)
    t = re.sub(r"\bjr\b\.?", "junior", t)
    return _WS.sub(" ", re.sub(r"[^a-z0-9+# ]+", " ", t)).strip()


def dedupe_key(company: str | None, title: str | None) -> str | None:
    """Stable key for 'same company + same title'. None when either is unknown."""
    c, t = normalize_company(company), normalize_title(title)
    if not c or not t:
        return None
    return hashlib.sha1(f"{c}|{t}".encode()).hexdigest()


class RunDeduper:
    """In-memory dedup of URLs within a single scheduler run (cheap pre-filter before the DB)."""

    def __init__(self) -> None:
        self._seen: set[str] = set()

    def add(self, normalized_url: str) -> bool:
        """True if newly added, False if already seen in this run."""
        if normalized_url in self._seen:
            return False
        self._seen.add(normalized_url)
        return True

    def __len__(self) -> int:
        return len(self._seen)
