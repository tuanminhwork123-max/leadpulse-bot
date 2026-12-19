from __future__ import annotations

import asyncio
import ipaddress
import json
import re
import socket
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable
from urllib.parse import urljoin, urlsplit

import httpx
from bs4 import BeautifulSoup

from app.models import RawLead

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"
_TAG_RE = re.compile(r"<[^>]+>")
MAX_CUSTOM_RSS_URLS = 10
MAX_REMOTE_RESPONSE_BYTES = 1_500_000
MAX_REMOTE_REDIRECTS = 3


def _clean_text(value: str | None) -> str:
    if not value:
        return ""
    stripped = _TAG_RE.sub(" ", value)
    return " ".join(stripped.split()).strip()


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_rss_xml(xml_text: str, source_name: str) -> list[RawLead]:
    """Parse an RSS 2.0 or Atom XML string into RawLead items, skipping malformed entries."""
    if not xml_text or not xml_text.strip():
        return []

    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return []

    leads: list[RawLead] = []

    # RSS 2.0 <item> elements
    items = root.findall(".//item")
    if items:
        for item in items:
            title = _clean_text(item.findtext("title"))
            url = _clean_text(item.findtext("link"))
            if not title or not url:
                continue

            published_at = _clean_text(item.findtext("pubDate")) or _utc_now_iso()
            summary = _clean_text(item.findtext("description"))
            budget_hint = _clean_text(item.findtext("budget"))

            leads.append(
                RawLead(
                    title=title,
                    source=source_name,
                    url=url,
                    published_at=published_at,
                    summary=summary,
                    budget_hint=budget_hint,
                )
            )
        return leads

    # Atom <entry> fallback
    for entry in root.iter():
        if entry.tag.split("}")[-1].lower() != "entry":
            continue
        title = ""
        url = ""
        fallback_url = ""
        published_at = ""
        summary = ""
        for child in entry:
            tag = child.tag.split("}")[-1].lower()
            if tag == "title":
                title = _clean_text(child.text)
            elif tag == "link":
                href = _clean_text(child.attrib.get("href") or child.text)
                rel = (child.attrib.get("rel") or "").strip().lower()
                if href:
                    if rel in ("", "alternate") and not url:
                        url = href
                    elif not fallback_url:
                        fallback_url = href
            elif tag in ("published", "updated") and not published_at:
                published_at = _clean_text(child.text)
            elif tag in ("summary", "content") and not summary:
                summary = _clean_text(child.text)
        final_url = url or fallback_url
        if not title or not final_url:
            continue
        leads.append(
            RawLead(
                title=title,
                source=source_name,
                url=final_url,
                published_at=published_at or _utc_now_iso(),
                summary=summary,
                budget_hint="",
            )
        )

    return leads


def parse_html_board(html_text: str, source_name: str) -> list[RawLead]:
    """Parse HTML job/opportunity board cards (<article class='listing'>)."""
    if not html_text or not html_text.strip():
        return []

    soup = BeautifulSoup(html_text, "html.parser")
    leads: list[RawLead] = []

    for article in soup.select("article.listing"):
        link_el = article.select_one("h2 a, h3 a, a[href]")
        title_el = article.select_one(".listing-title") or link_el

        title = _clean_text(title_el.get_text(" ", strip=True) if title_el else "")
        url = _clean_text(link_el.get("href") if link_el and link_el.has_attr("href") else "")
        if not title or not url:
            continue

        budget_el = article.select_one(".budget")
        summary_el = article.select_one(".summary, p")
        time_el = article.select_one("time.published-at, time, .published-at")

        budget_hint = _clean_text(budget_el.get_text(" ", strip=True) if budget_el else "")
        summary = _clean_text(summary_el.get_text(" ", strip=True) if summary_el else "")
        published_at = ""
        if time_el:
            published_at = _clean_text(
                time_el.get("datetime") or time_el.get_text(" ", strip=True)
            )

        leads.append(
            RawLead(
                title=title,
                source=source_name,
                url=url,
                published_at=published_at or _utc_now_iso(),
                summary=summary,
                budget_hint=budget_hint,
            )
        )

    return leads


def parse_json_feed(json_text: str, source_name: str) -> list[RawLead]:
    """Parse JSON RFP/opportunity feed (either {'items': [...]} or a top-level list)."""
    if not json_text or not json_text.strip():
        return []

    try:
        payload = json.loads(json_text)
    except json.JSONDecodeError:
        return []

    if isinstance(payload, dict):
        raw_items = payload.get("items", [])
        effective_source = _clean_text(str(payload.get("source") or "")) or source_name
    elif isinstance(payload, list):
        raw_items = payload
        effective_source = source_name
    else:
        return []

    if not isinstance(raw_items, list):
        return []

    leads: list[RawLead] = []
    for entry in raw_items:
        if not isinstance(entry, dict):
            continue
        title = _clean_text(str(entry.get("title") or ""))
        url = _clean_text(str(entry.get("url") or entry.get("link") or ""))
        if not title or not url:
            continue

        published_at = _clean_text(
            str(entry.get("published_at") or entry.get("date") or "")
        ) or _utc_now_iso()
        summary = _clean_text(
            str(entry.get("summary") or entry.get("description") or "")
        )
        budget_hint = _clean_text(
            str(entry.get("budget_hint") or entry.get("budget") or "")
        )

        leads.append(
            RawLead(
                title=title,
                source=effective_source,
                url=url,
                published_at=published_at,
                summary=summary,
                budget_hint=budget_hint,
            )
        )

    return leads


def load_fixture_leads(fixtures_dir: Path = FIXTURES_DIR) -> list[RawLead]:
    """Load and parse all built-in offline fixture feeds."""
    collected: list[RawLead] = []

    rss_path = fixtures_dir / "remote_ai_rss.xml"
    if rss_path.exists():
        collected.extend(
            parse_rss_xml(rss_path.read_text(encoding="utf-8"), "Remote AI RSS")
        )

    html_path = fixtures_dir / "b2b_automation_board.html"
    if html_path.exists():
        collected.extend(
            parse_html_board(html_path.read_text(encoding="utf-8"), "B2B Automation Board")
        )

    json_path = fixtures_dir / "startup_rfp_feed.json"
    if json_path.exists():
        collected.extend(
            parse_json_feed(json_path.read_text(encoding="utf-8"), "Startup RFP Feed")
        )

    return collected


def _is_global_ip(raw_ip: str) -> bool:
    """Return True only for globally routable unicast IP addresses."""
    try:
        ip = ipaddress.ip_address(raw_ip)
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_global and not ip.is_multicast


async def _is_safe_remote_url(url: str) -> bool:
    """Validate that a user-supplied URL uses http(s) and resolves only to global IPs."""
    try:
        parsed = urlsplit(url)
    except ValueError:
        return False
    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"}:
        return False
    if parsed.username or parsed.password:
        return False
    hostname = (parsed.hostname or "").strip().rstrip(".")
    if not hostname:
        return False
    try:
        port = parsed.port or (443 if scheme == "https" else 80)
    except ValueError:
        return False

    try:
        ipaddress.ip_address(hostname)
    except ValueError:
        pass
    else:
        return _is_global_ip(hostname)

    try:
        loop = asyncio.get_running_loop()
        addr_infos = await loop.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    except OSError:
        return False

    if not addr_infos:
        return False
    return all(_is_global_ip(info[4][0]) for info in addr_infos)


async def _fetch_remote_source(client: httpx.AsyncClient, url: str) -> list[RawLead]:
    """Fetch a single remote RSS/JSON/HTML source safely without SSRF or OOM risk."""
    current_url = url.strip()
    if not current_url:
        return []

    content_type = ""
    raw_bytes = bytearray()
    encoding = "utf-8"

    for _ in range(MAX_REMOTE_REDIRECTS + 1):
        if not await _is_safe_remote_url(current_url):
            return []

        try:
            async with client.stream("GET", current_url, follow_redirects=False) as response:
                if 300 <= response.status_code < 400 and "location" in response.headers:
                    try:
                        current_url = urljoin(current_url, response.headers["location"].strip())
                    except ValueError:
                        return []
                    continue

                if not (200 <= response.status_code < 300):
                    return []

                content_length = response.headers.get("content-length")
                if content_length:
                    try:
                        if int(content_length) > MAX_REMOTE_RESPONSE_BYTES:
                            return []
                    except ValueError:
                        pass

                raw_bytes.clear()
                async for chunk in response.aiter_bytes(chunk_size=65536):
                    if len(raw_bytes) + len(chunk) > MAX_REMOTE_RESPONSE_BYTES:
                        return []
                    raw_bytes.extend(chunk)

                content_type = response.headers.get("content-type", "").lower()
                encoding = response.encoding or "utf-8"
                break
        except httpx.HTTPError:
            return []
    else:
        return []

    try:
        text = raw_bytes.decode(encoding, errors="replace")
    except LookupError:
        text = raw_bytes.decode("utf-8", errors="replace")
    source_name = f"Live Feed ({httpx.URL(current_url).host or 'remote'})"

    if "json" in content_type or text.lstrip().startswith(("{", "[")):
        return parse_json_feed(text, source_name)
    if "html" in content_type and "<article" in text.lower():
        return parse_html_board(text, source_name)
    return parse_rss_xml(text, source_name)


async def collect_all_sources(
    custom_rss_urls: Iterable[str] | None = None,
    include_fixtures: bool = True,
) -> list[RawLead]:
    """Collect leads from offline fixtures and optional remote RSS/JSON/HTML URLs concurrently."""
    leads: list[RawLead] = []
    if include_fixtures:
        leads.extend(load_fixture_leads())

    urls = [
        u.strip() for u in (custom_rss_urls or []) if u and u.strip()
    ][:MAX_CUSTOM_RSS_URLS]
    if urls:
        headers = {"User-Agent": "LeadPulseAutomator/1.0 (+https://leadpulse.local)"}
        async with httpx.AsyncClient(timeout=8.0, headers=headers) as client:
            batches = await asyncio.gather(
                *(_fetch_remote_source(client, url) for url in urls),
                return_exceptions=True,
            )
            for batch in batches:
                if isinstance(batch, list):
                    leads.extend(batch)

    return leads
