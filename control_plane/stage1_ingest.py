from datetime import datetime, timezone
import hashlib
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse
from bs4 import BeautifulSoup
import requests
from schemas import RawTrendItem

HN_TOP_URL = "https://hacker-news.firebaseio.com/v0/topstories.json"
HN_ITEM_URL = "https://hacker-news.firebaseio.com/v0/item/{}.json"
GITHUB_TRENDING_URL = "https://github.com/trending?since=daily"


def canonicalize_url(raw_url: str) -> str:
    parsed = urlparse(raw_url.strip())
    clean_query = urlencode(
        [(k, v) for k, v in parse_qsl(parsed.query) if not k.lower().startswith("utm_")]
    )
    normalized = parsed._replace(
        scheme=parsed.scheme.lower() or "https",
        netloc=parsed.netloc.lower(),
        path=parsed.path.rstrip("/") or "/",
        query=clean_query,
        fragment="",
    )
    return urlunparse(normalized)


def hash_url(canonical_url: str) -> str:
    return hashlib.sha256(canonical_url.encode("utf-8")).hexdigest()[:24]


def fetch_hackernews(limit: int = 15) -> list[RawTrendItem]:
    resp = requests.get(HN_TOP_URL, timeout=10)
    resp.raise_for_status()
    story_ids = resp.json()[:limit]

    items: list[RawTrendItem] = []
    now = datetime.now(timezone.utc)
    for sid in story_ids:
        r = requests.get(HN_ITEM_URL.format(sid), timeout=8)
        if not r.ok:
            continue
        data = r.json() or {}
        raw_url = data.get("url")
        title = data.get("title")
        if data.get("type") != "story" or not raw_url or not title:
            continue

        c_url = canonicalize_url(raw_url)
        repo_slug = None
        if "github.com/" in c_url:
            parts = urlparse(c_url).path.strip("/").split("/")
            if len(parts) >= 2:
                repo_slug = f"{parts[0]}/{parts[1]}"

        items.append(
            RawTrendItem(
                source="hackernews",
                canonical_url=c_url,
                url_hash=hash_url(c_url),
                title=title,
                repo_slug=repo_slug,
                stars=int(data.get("score", 0)),
                summary=f"HN score: {data.get('score', 0)}, comments: {data.get('descendants', 0)}",
                fetched_at=now,
            )
        )
    return items


def fetch_github_trending(limit: int = 15) -> list[RawTrendItem]:
    resp = requests.get(
        GITHUB_TRENDING_URL,
        headers={"User-Agent": "TrendBenchIngest/1.0"},
        timeout=12,
    )
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")

    items: list[RawTrendItem] = []
    now = datetime.now(timezone.utc)
    for article in soup.select("article.Box-row")[:limit]:
        h2_link = article.select_one("h2 a")
        if not h2_link or not h2_link.get("href"):
            continue
        repo_slug = h2_link["href"].strip("/")
        c_url = canonicalize_url(f"https://github.com/{repo_slug}")
        desc_el = article.select_one("p")
        lang_el = article.select_one("[itemprop='programmingLanguage']")
        stars_el = article.select_one("a[href$='/stargazers']")

        stars = 0
        if stars_el:
            digits = "".join(ch for ch in stars_el.get_text() if ch.isdigit())
            stars = int(digits) if digits else 0

        items.append(
            RawTrendItem(
                source="github_trending",
                canonical_url=c_url,
                url_hash=hash_url(c_url),
                title=repo_slug,
                repo_slug=repo_slug,
                stars=stars,
                language=lang_el.get_text(strip=True) if lang_el else None,
                summary=desc_el.get_text(strip=True) if desc_el else "",
                fetched_at=now,
            )
        )
    return items


def collect_all_trends() -> list[RawTrendItem]:
    seen: dict[str, RawTrendItem] = {}
    for item in fetch_github_trending(15) + fetch_hackernews(15):
        if item.url_hash not in seen:
            seen[item.url_hash] = item
    return list(seen.values())