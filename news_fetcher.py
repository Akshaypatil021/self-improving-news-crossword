"""Real RSS news fetcher, per-day cache, and persona-isolated news view.

Fetches real news articles from public RSS/Atom feeds and date-bounded
Google News RSS queries across three core topics:
  - sports
  - entertainment
  - current_affairs

Uses the Python standard library by default (with optional ``requests``
fallback for HTTP fetching) and caches normalized daily results under
``data/news/<YYYY-MM-DD>.json``.

CLI usage:
    python news_fetcher.py 2026-12-30
"""

from __future__ import annotations

import argparse
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
import html
import json
from pathlib import Path
import re
import sys
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote_plus
from urllib.request import Request, urlopen
import xml.etree.ElementTree as ET

try:
    import requests as _requests  # type: ignore[import-not-found]
except ImportError:
    _requests = None

CORE_TOPICS = ("sports", "entertainment", "current_affairs")
VALID_TOPICS = ("sports", "entertainment", "current_affairs", "other")

PERSONA_TOPICS = {
    "sports_fan": "sports",
    "entertainment_fan": "entertainment",
    "current_affairs_fan": "current_affairs",
}

USER_AGENT = (
    "Mozilla/5.0 (compatible; dubdub-crossword-news-fetcher/1.0; "
    "+https://example.org/bot)"
)
HTTP_TIMEOUT_SECONDS = 12
ARTICLE_FETCH_TIMEOUT_SECONDS = 4
MAX_ARTICLES_PER_TOPIC = 10
MAX_PAGE_ENRICH_PER_TOPIC = 6
MIN_SUMMARY_LEN_FOR_ENRICH = 220
MAX_FULL_TEXT_CHARS = 2500

# Anti-bot / challenge indicators; if encountered, do not retry or bypass.
CHALLENGE_MARKERS = (
    "verify you are human",
    "checking your browser",
    "cf-browser-verification",
    "cloudflare",
    "recaptcha",
    "hcaptcha",
    "turnstile",
    "enable javascript and cookies",
    "access denied",
)

# Direct RSS feeds per topic.
DIRECT_FEEDS: dict[str, list[str]] = {
    "sports": [
        "https://feeds.bbci.co.uk/sport/rss.xml",
        "https://www.theguardian.com/uk/sport/rss",
        "https://www.espn.com/espn/rss/news",
        "https://www.skysports.com/rss/12040",
    ],
    "entertainment": [
        "https://feeds.bbci.co.uk/news/entertainment_and_arts/rss.xml",
        "https://www.theguardian.com/uk/culture/rss",
        "https://variety.com/feed/",
        "https://www.hollywoodreporter.com/feed/",
    ],
    "current_affairs": [
        "https://feeds.bbci.co.uk/news/world/rss.xml",
        "https://www.theguardian.com/world/rss",
        "https://www.aljazeera.com/xml/rss/all.xml",
        "https://www.thehindu.com/news/international/feeder/default.rss",
        "https://indianexpress.com/section/world/feed/",
    ],
}

# Google News RSS query templates per topic (primary + broader fallback).
GOOGLE_NEWS_QUERIES: dict[str, list[str]] = {
    "sports": [
        "cricket OR football OR tennis OR basketball OR formula 1 OR olympics",
        "sports match win championship tournament league goal wicket",
    ],
    "entertainment": [
        "movie OR film OR album OR music OR streaming OR concert OR television",
        "entertainment cinema actor singer director box office trailer awards",
    ],
    "current_affairs": [
        "economy OR summit OR election OR climate OR policy OR diplomacy OR government",
        "world news minister parliament budget treaty inflation trade",
    ],
}

_TAG_RE = re.compile(r"<[^>]+>")
_SCRIPT_STYLE_RE = re.compile(
    r"<(script|style|noscript|header|footer|nav)\b[^>]*>.*?</\1>",
    re.IGNORECASE | re.DOTALL,
)
_P_TAG_RE = re.compile(r"<p\b[^>]*>(.*?)</p>", re.IGNORECASE | re.DOTALL)
_WS_RE = re.compile(r"\s+")
_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")


def _validate_iso_date(news_date: str) -> date:
    """Validate and return a ``datetime.date`` from a ``YYYY-MM-DD`` string."""
    if not isinstance(news_date, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", news_date):
        raise ValueError(f"news_date must be YYYY-MM-DD, got: {news_date!r}")
    return date.fromisoformat(news_date)


def _clean_text(raw: str | None) -> str:
    """Strip HTML tags, unescape entities, and collapse whitespace."""
    if not raw:
        return ""
    text = _SCRIPT_STYLE_RE.sub(" ", raw)
    text = _TAG_RE.sub(" ", text)
    text = html.unescape(text)
    return _WS_RE.sub(" ", text).strip()


def _normalize_title_key(title: str) -> str:
    """Normalize a headline for deduplication."""
    return _NON_ALNUM_RE.sub("", title.lower())


def _is_valid_http_url(url: str) -> bool:
    return isinstance(url, str) and (url.startswith("http://") or url.startswith("https://"))


def _local_name(tag: str) -> str:
    """Strip XML namespace prefix from an ElementTree tag name."""
    if "}" in tag:
        return tag.split("}", 1)[1].lower()
    return tag.lower()


def _child_text(elem: ET.Element, *names: str) -> str:
    """Return first non-empty direct child text matching any local tag name."""
    wanted = {n.lower() for n in names}
    for child in elem:
        if _local_name(child.tag) in wanted:
            txt = "".join(child.itertext()).strip()
            if txt:
                return txt
    return ""


def _child_link(elem: ET.Element) -> str:
    """Extract an HTTP(S) link from RSS ``<link>`` or Atom ``<link href=.../>``."""
    for child in elem:
        if _local_name(child.tag) != "link":
            continue
        href = child.attrib.get("href", "").strip()
        rel = child.attrib.get("rel", "alternate").strip().lower()
        if href and rel in ("", "alternate") and _is_valid_http_url(href):
            return href
        txt = "".join(child.itertext()).strip()
        if txt and _is_valid_http_url(txt):
            return txt
    guid = _child_text(elem, "guid", "id")
    if _is_valid_http_url(guid):
        return guid
    return ""


def _parse_pub_date(raw_date: str) -> date | None:
    """Parse RFC 2822 or ISO 8601 publication timestamps into a UTC date."""
    if not raw_date:
        return None
    raw_date = raw_date.strip()
    try:
        dt = parsedate_to_datetime(raw_date)
        if dt.tzinfo is not None:
            dt = dt.astimezone(timezone.utc)
        return dt.date()
    except (TypeError, ValueError, IndexError):
        pass

    candidate = raw_date.replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(candidate)
        if dt.tzinfo is not None:
            dt = dt.astimezone(timezone.utc)
        return dt.date()
    except ValueError:
        pass

    match = re.search(r"(\d{4}-\d{2}-\d{2})", raw_date)
    if match:
        try:
            return date.fromisoformat(match.group(1))
        except ValueError:
            return None
    return None


def _http_get(url: str, timeout: int = HTTP_TIMEOUT_SECONDS) -> bytes:
    """Fetch raw bytes using stdlib ``urllib`` with optional ``requests`` fallback."""
    headers = {"User-Agent": USER_AGENT, "Accept": "application/rss+xml, application/xml, text/xml, text/html, */*"}
    try:
        req = Request(url, headers=headers)
        with urlopen(req, timeout=timeout) as resp:
            return resp.read()
    except (HTTPError, URLError, TimeoutError, OSError) as urllib_err:
        if _requests is None:
            raise urllib_err
        resp = _requests.get(url, headers=headers, timeout=timeout)
        resp.raise_for_status()
        return resp.content


def _google_news_rss_url(query: str, target_date: date) -> str:
    """Build a date-bounded Google News RSS search URL for ``target_date``."""
    after_date = (target_date - timedelta(days=1)).isoformat()
    before_date = (target_date + timedelta(days=1)).isoformat()
    full_query = f"({query}) after:{after_date} before:{before_date}"
    return (
        "https://news.google.com/rss/search"
        f"?q={quote_plus(full_query)}&hl=en-US&gl=US&ceid=US:en"
    )


def _strip_google_source_suffix(title: str, source_name: str) -> str:
    """Clean trailing ' - Publisher Name' added by Google News RSS titles."""
    title = title.strip()
    if source_name:
        suffix = f" - {source_name.strip()}"
        if title.endswith(suffix) and len(title) > len(suffix) + 10:
            return title[: -len(suffix)].strip()
    return title


def _parse_feed_xml(xml_bytes: bytes, topic: str) -> list[dict[str, Any]]:
    """Parse RSS 2.0 or Atom XML bytes into candidate article records."""
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError:
        return []

    candidates: list[dict[str, Any]] = []
    for elem in root.iter():
        tag = _local_name(elem.tag)
        if tag not in ("item", "entry"):
            continue

        raw_title = _child_text(elem, "title")
        source_name = _child_text(elem, "source")
        title = _clean_text(_strip_google_source_suffix(raw_title, source_name))
        url = _child_link(elem)
        if not title or not _is_valid_http_url(url):
            continue

        raw_summary = _child_text(elem, "description", "summary")
        raw_content = _child_text(elem, "encoded", "content")
        summary = _clean_text(raw_summary)
        content = _clean_text(raw_content)

        # Prefer richest text available from the feed entry.
        if content and len(content) >= len(summary):
            full_text = content
            if not summary:
                summary = content[:360].rsplit(" ", 1)[0] if len(content) > 360 else content
        else:
            full_text = summary or title
            if not summary:
                summary = title

        # Include title context in full_text if feed description is very brief.
        if title.lower() not in full_text.lower():
            full_text = f"{title}. {full_text}".strip()

        raw_pub = _child_text(elem, "pubdate", "published", "updated", "date")
        parsed_date = _parse_pub_date(raw_pub)

        candidates.append(
            {
                "title": title,
                "url": url,
                "raw_published_date": parsed_date,
                "topic": topic,
                "summary": summary[:600],
                "full_text": full_text[:MAX_FULL_TEXT_CHARS],
            }
        )
    return candidates


def _try_enrich_full_text(url: str, existing_text: str) -> str:
    """Best-effort paragraph extraction from non-redirector news article URLs.

    Never attempts to solve or bypass anti-bot challenges; falls back cleanly
    to ``existing_text`` on any failure or challenge marker.
    """
    if "news.google.com" in url.lower():
        return existing_text
    try:
        raw_html = _http_get(url, timeout=ARTICLE_FETCH_TIMEOUT_SECONDS).decode(
            "utf-8", errors="ignore"
        )
    except Exception:
        return existing_text

    lowered = raw_html[:10000].lower()
    if any(marker in lowered for marker in CHALLENGE_MARKERS):
        return existing_text

    cleaned_html = _SCRIPT_STYLE_RE.sub(" ", raw_html)
    paragraphs: list[str] = []
    for match in _P_TAG_RE.finditer(cleaned_html):
        p_text = _clean_text(match.group(1))
        if len(p_text) >= 60:
            paragraphs.append(p_text)
        if sum(len(p) for p in paragraphs) >= MAX_FULL_TEXT_CHARS:
            break

    extracted = " ".join(paragraphs).strip()
    if len(extracted) > len(existing_text) + 80:
        return extracted[:MAX_FULL_TEXT_CHARS]
    return existing_text


def _normalize_article(candidate: dict[str, Any], news_date: str) -> dict[str, str]:
    """Emit an article strictly conforming to the module contract schema."""
    topic = candidate.get("topic", "other")
    if topic not in VALID_TOPICS:
        topic = "other"
    title = str(candidate.get("title", "")).strip()
    url = str(candidate.get("url", "")).strip()
    summary = str(candidate.get("summary", "")).strip() or title
    full_text = str(candidate.get("full_text", "")).strip() or summary
    return {
        "title": title,
        "url": url,
        "published_date": news_date,
        "topic": topic,
        "summary": summary,
        "full_text": full_text,
    }


def _load_valid_cache(cache_path: Path, news_date: str) -> list[dict[str, str]] | None:
    """Load cached articles if valid JSON and every entry conforms to schema."""
    if not cache_path.is_file():
        return None
    try:
        data = json.loads(cache_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None

    if not isinstance(data, list) or not data:
        return None

    normalized: list[dict[str, str]] = []
    for item in data:
        if not isinstance(item, dict):
            return None
        url = str(item.get("url", "")).strip()
        title = str(item.get("title", "")).strip()
        pub = str(item.get("published_date", "")).strip()
        if not title or not _is_valid_http_url(url) or pub != news_date:
            return None
        normalized.append(_normalize_article(item, news_date))
    return normalized


def _save_cache(cache_path: Path, articles: list[dict[str, str]]) -> None:
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.write_text(
        json.dumps(articles, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )


def _select_topic_articles(
    candidates: list[dict[str, Any]],
    target_date: date,
    min_per_topic: int,
    max_per_topic: int,
    seen_titles: set[str],
    seen_urls: set[str],
) -> list[dict[str, str]]:
    """Deduplicate and prioritize exact-date items, then ±1 day boundary items."""
    news_date = target_date.isoformat()
    exact_bucket: list[dict[str, Any]] = []
    near_bucket: list[dict[str, Any]] = []
    undated_bucket: list[dict[str, Any]] = []

    for item in candidates:
        title_key = _normalize_title_key(item["title"])
        url = item["url"]
        if not title_key or title_key in seen_titles or url in seen_urls:
            continue
        raw_dt: date | None = item.get("raw_published_date")
        if raw_dt == target_date:
            exact_bucket.append(item)
        elif raw_dt is not None and abs((raw_dt - target_date).days) <= 1:
            near_bucket.append(item)
        elif raw_dt is None:
            undated_bucket.append(item)

    chosen: list[dict[str, Any]] = []
    limit = max(min_per_topic, max_per_topic)

    def _take_from(bucket: list[dict[str, Any]], cap: int) -> None:
        for item in bucket:
            if len(chosen) >= cap:
                break
            title_key = _normalize_title_key(item["title"])
            url = item["url"]
            if title_key in seen_titles or url in seen_urls:
                continue
            seen_titles.add(title_key)
            seen_urls.add(url)
            chosen.append(item)

    _take_from(exact_bucket, limit)
    if len(chosen) < min_per_topic:
        _take_from(near_bucket, min_per_topic)
    if len(chosen) < min_per_topic:
        _take_from(undated_bucket, min_per_topic)

    enriched: list[dict[str, str]] = []
    enrich_count = 0
    for item in chosen:
        if (
            enrich_count < MAX_PAGE_ENRICH_PER_TOPIC
            and len(item.get("full_text", "")) < MIN_SUMMARY_LEN_FOR_ENRICH
        ):
            item["full_text"] = _try_enrich_full_text(item["url"], item["full_text"])
            enrich_count += 1
        enriched.append(_normalize_article(item, news_date))
    return enriched


def fetch_news_for_date(
    news_date: str,
    cache_dir: str = "data/news",
    min_per_topic: int = 4,
) -> list[dict]:
    """Fetch and cache real RSS news articles for ``news_date`` (``YYYY-MM-DD``).

    Reads from ``<cache_dir>/<news_date>.json`` if a valid cache file already
    exists. Otherwise fetches date-bounded Google News RSS searches and curated
    direct RSS feeds for ``sports``, ``entertainment``, and ``current_affairs``.

    Every returned article satisfies:
        {
            "title": str,
            "url": str (starts with http/https),
            "published_date": news_date,
            "topic": "sports" | "entertainment" | "current_affairs" | "other",
            "summary": str,
            "full_text": str,
        }

    Raises:
        ValueError: If ``news_date`` is not a valid ``YYYY-MM-DD`` date.
        RuntimeError: If no cache exists and live RSS feeds cannot provide articles
            (e.g., network blocked in a sandbox).
    """
    target_date = _validate_iso_date(news_date)
    cache_path = Path(cache_dir) / f"{news_date}.json"

    cached = _load_valid_cache(cache_path, news_date)
    if cached is not None:
        return cached

    all_articles: list[dict[str, str]] = []
    seen_titles: set[str] = set()
    seen_urls: set[str] = set()
    feed_errors: list[str] = []

    for topic in CORE_TOPICS:
        candidates: list[dict[str, Any]] = []
        urls_to_fetch = [
            _google_news_rss_url(q, target_date) for q in GOOGLE_NEWS_QUERIES[topic]
        ] + list(DIRECT_FEEDS[topic])

        for feed_url in urls_to_fetch:
            try:
                xml_bytes = _http_get(feed_url)
            except Exception as exc:
                feed_errors.append(f"{topic} [{feed_url}]: {type(exc).__name__}: {exc}")
                continue
            parsed = _parse_feed_xml(xml_bytes, topic)
            candidates.extend(parsed)

        selected = _select_topic_articles(
            candidates=candidates,
            target_date=target_date,
            min_per_topic=min_per_topic,
            max_per_topic=MAX_ARTICLES_PER_TOPIC,
            seen_titles=seen_titles,
            seen_urls=seen_urls,
        )
        all_articles.extend(selected)

    if not all_articles:
        sample_errs = "; ".join(feed_errors[:3])
        raise RuntimeError(
            f"Unable to fetch live RSS news for {news_date} and no cache found at "
            f"{cache_path}. Sample errors: {sample_errs or 'no matching entries returned'}"
        )

    _save_cache(cache_path, all_articles)
    return all_articles


def load_persona_view(articles: list[dict], persona: str) -> list[dict]:
    """Return a persona-isolated view of ``articles`` without mutating inputs.

    - ``sports_fan``: full article dict (including ``summary`` and ``full_text``)
      for ``sports``; headline-only (no ``summary``, ``full_text``, or ``url``)
      for all other topics.
    - ``entertainment_fan``: full article dict for ``entertainment``;
      headline-only for all other topics.
    - ``current_affairs_fan``: full article dict for ``current_affairs``;
      headline-only for all other topics.
    """
    if persona not in PERSONA_TOPICS:
        raise ValueError(
            f"Unknown persona {persona!r}; expected one of {sorted(PERSONA_TOPICS)}"
        )
    target_topic = PERSONA_TOPICS[persona]
    view: list[dict] = []

    for article in articles:
        topic = str(article.get("topic", "other"))
        title = str(article.get("title", ""))
        published_date = str(article.get("published_date", ""))
        if topic == target_topic:
            summary = str(article.get("summary", ""))
            full_text = str(article.get("full_text", "")) or summary
            view.append(
                {
                    "title": title,
                    "url": str(article.get("url", "")),
                    "published_date": published_date,
                    "topic": topic,
                    "summary": summary,
                    "full_text": full_text,
                }
            )
        else:
            # Strictly withhold summary, full_text, and url (slugs can leak facts).
            view.append(
                {
                    "title": title,
                    "published_date": published_date,
                    "topic": topic,
                }
            )
    return view


def _build_cli_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Fetch and cache real RSS news articles for a given YYYY-MM-DD date."
    )
    parser.add_argument("news_date", help="Target date in YYYY-MM-DD format (e.g. 2026-12-30)")
    parser.add_argument(
        "--cache-dir",
        default="data/news",
        help="Directory for per-day JSON cache (default: data/news)",
    )
    parser.add_argument(
        "--min-per-topic",
        type=int,
        default=4,
        help="Minimum articles desired per core topic (default: 4)",
    )
    parser.add_argument(
        "--force-refresh",
        action="store_true",
        help="Ignore existing cache file for this date and re-fetch live feeds",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_cli_parser().parse_args(argv)
    _validate_iso_date(args.news_date)
    cache_path = Path(args.cache_dir) / f"{args.news_date}.json"
    if args.force_refresh and cache_path.exists():
        cache_path.unlink()

    try:
        articles = fetch_news_for_date(
            args.news_date,
            cache_dir=args.cache_dir,
            min_per_topic=args.min_per_topic,
        )
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    counts: dict[str, int] = {t: 0 for t in CORE_TOPICS}
    counts["other"] = 0
    for art in articles:
        t = art.get("topic", "other")
        counts[t] = counts.get(t, 0) + 1

    print(f"Fetched {len(articles)} articles for {args.news_date} -> {cache_path}")
    print(f"Topic counts: {counts}")
    for art in articles[:6]:
        print(f"  [{art['topic']}] ({art['published_date']}) {art['title']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
