from __future__ import annotations

import asyncio
import json
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

import httpx
from bs4 import BeautifulSoup

from app.models import RawLead

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"
_TAG_RE = re.compile(r"<[^>]+>")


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
        if not entry.tag.endswith("entry"):
            continue
        title = ""
        url = ""
        published_at = ""
        summary = ""
        for child in entry:
            tag = child.tag.split("}")[-1].lower()
            if tag == "title":
                title = _clean_text(child.text)
            elif tag == "link":
                url = _clean_text(child.attrib.get("href") or child.text)
            elif tag in ("published", "updated") and not published_at:
                published_at = _clean_text(child.text)
            elif tag in ("summary", "content") and not summary:
                summary = _clean_text(child.text)
        if not title or not url:
            continue
        leads.append(
            RawLead(
                title=title,
                source=source_name,
                url=url,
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


async def _fetch_remote_source(client: httpx.AsyncClient, url: str) -> list[RawLead]:
    """Fetch a single remote RSS/JSON/HTML source safely without crashing the pipeline."""
    clean_url = url.strip()
    if not clean_url:
        return []

    try:
        response = await client.get(clean_url, follow_redirects=True)
        response.raise_for_status()
    except httpx.HTTPError:
        return []

    content_type = response.headers.get("content-type", "").lower()
    text = response.text
    source_name = f"Live Feed ({httpx.URL(clean_url).host or 'remote'})"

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

    urls = [u.strip() for u in (custom_rss_urls or []) if u and u.strip()]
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
