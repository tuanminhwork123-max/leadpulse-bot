from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import datetime, timezone
from typing import Literal
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import httpx

from app.models import LeadItem, RawLead, ScoringProfile

_TRACKING_PARAMS = {"utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content", "ref"}
_B2B_INTENT_TERMS = (
    "b2b",
    "pipeline",
    "api",
    "microservice",
    "rfp",
    "erp",
    "crm",
    "invoice",
    "claims",
    "workflow",
    "webhook",
    "sync",
    "saas",
)
_DOLLAR_RE = re.compile(r"\$\s*(\d[\d,]*(?:\.\d+)?)\s*(?:/\s*(hr|hour))?", re.IGNORECASE)


def normalize_url(url: str) -> str:
    """Canonicalize URL for deterministic SHA-256 deduplication."""
    raw = (url or "").strip()
    if not raw:
        return ""
    try:
        parts = urlsplit(raw)
    except ValueError:
        return raw.lower()
    scheme = (parts.scheme or "https").lower()
    netloc = parts.netloc.lower()
    path = parts.path.rstrip("/") or "/"
    filtered_query = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=False)
        if k.lower() not in _TRACKING_PARAMS
    ]
    filtered_query.sort()
    query = urlencode(filtered_query)
    return urlunsplit((scheme, netloc, path, query, ""))


def compute_url_hash(url: str) -> str:
    canonical = normalize_url(url)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _keyword_matches(keyword: str, text: str) -> bool:
    kw = keyword.strip().lower()
    if not kw or not text:
        return False
    if re.fullmatch(r"[a-z0-9]+", kw):
        return bool(re.search(rf"\b{re.escape(kw)}\b", text))
    return kw in text


def _budget_bonus(budget_hint: str) -> int:
    if not budget_hint:
        return 0
    match = _DOLLAR_RE.search(budget_hint)
    if not match:
        return 0
    amount = float(match.group(1).replace(",", ""))
    is_hourly = bool(match.group(2))
    if is_hourly:
        if amount >= 50:
            return 8
        if amount >= 30:
            return 5
        return 2
    if amount >= 5000:
        return 11
    if amount >= 2000:
        return 8
    if amount >= 1000:
        return 5
    return 0


def _build_pitch_angle(lead: RawLead, matched_tags: list[str], priority: str) -> str:
    tags_lower = set(matched_tags)
    title_l = lead.title.lower()

    if priority == "LOW":
        return "Deprioritize or auto-archive: outside core Python/AI automation scope or low-margin fit."

    if "real estate" in title_l:
        return (
            "Pitch an async PropTech deal scraper + FastAPI scoring engine with AI deal ranking "
            "and real-time Telegram alerts for off-market listings."
        )
    if "claims" in title_l or "healthcare" in title_l:
        return (
            "Offer a HIPAA-conscious FastAPI PDF/OCR verification service with audit trails, "
            "schema validation, and formula-safe CSV billing exports."
        )
    if "logistics" in title_l or "bill-of-lading" in title_l:
        return (
            "Propose an automated shipping-PDF OCR parser with discrepancy rules and idempotent "
            "ERP/Telegram webhook delivery built for 1,500+ weekly docs."
        )
    if "crm" in title_l or "hubspot" in title_l or "prospecting" in title_l:
        return (
            "Position an async B2B directory scraper + FastAPI enrichment endpoint with SHA-256 "
            "deduplication and clean HubSpot webhook sync."
        )
    if "rag" in title_l or "document q&a" in title_l:
        return (
            "Propose a typed FastAPI PDF-ingestion & RAG microservice with clause extraction, "
            "Gemini summarization, and structured compliance CSV exports."
        )
    if "ocr" in tags_lower or "pdf" in tags_lower:
        return (
            "Offer a production FastAPI PDF/OCR extraction pipeline with validation rules, "
            "formula-safe CSV/Sheets export, and a 48-hour accuracy benchmark on sample docs."
        )
    if "scraper" in tags_lower or "telegram" in tags_lower:
        return (
            "Pitch an async httpx/BeautifulSoup ingestion bot with SQLite deduplication, "
            "AI lead scoring, and instant Telegram/webhook delivery plus an ops dashboard."
        )
    if "fastapi" in tags_lower or "llm" in tags_lower or "ai" in tags_lower:
        return (
            "Propose a typed FastAPI microservice with deterministic + Gemini hybrid scoring, "
            "automated tests, and Docker/Render deployment ready for handoff."
        )
    if "webhook" in tags_lower or "automation" in tags_lower:
        return (
            "Position a resilient Python webhook & ETL sync service with idempotent retries, "
            "structured logging, and live ops visibility."
        )
    top_tags = ", ".join(matched_tags[:3]) if matched_tags else "Python automation"
    return (
        f"Lead with a clean {top_tags} prototype, clear milestones, and automated "
        f"verification tests tailored to {lead.source}."
    )


def score_lead_deterministic(
    lead: RawLead,
    profile: ScoringProfile,
    first_seen_at: str | None = None,
) -> LeadItem:
    """Compute a 0..100 relevance score, priority tier, matched tags, and tailored pitch angle."""
    title_lower = lead.title.lower()
    summary_lower = lead.summary.lower()
    budget_lower = lead.budget_hint.lower()
    combined_body = f"{summary_lower} {budget_lower}".strip()

    score = 22
    matched_tags: list[str] = []
    seen_kw: set[str] = set()

    for raw_kw in profile.target_keywords:
        kw = raw_kw.strip().lower()
        if not kw or kw in seen_kw:
            continue
        seen_kw.add(kw)

        in_title = _keyword_matches(kw, title_lower)
        in_body = _keyword_matches(kw, combined_body)

        if in_title:
            score += 12
            matched_tags.append(kw)
            if in_body:
                score += 2
        elif in_body:
            score += 7
            matched_tags.append(kw)

    score += _budget_bonus(lead.budget_hint)

    if matched_tags and any(_keyword_matches(term, f"{title_lower} {summary_lower}") for term in _B2B_INTENT_TERMS):
        score += 7

    seen_neg: set[str] = set()
    for raw_neg in profile.negative_keywords:
        neg = raw_neg.strip().lower()
        if not neg or neg in seen_neg:
            continue
        seen_neg.add(neg)
        if _keyword_matches(neg, title_lower):
            score -= 40
        elif _keyword_matches(neg, combined_body):
            score -= 30

    score = max(0, min(100, score))

    priority: Literal["HIGH", "MEDIUM", "LOW"]
    if score >= profile.min_alert_score:
        priority = "HIGH"
    elif score >= 45:
        priority = "MEDIUM"
    else:
        priority = "LOW"

    url_hash = compute_url_hash(lead.url)
    seen_ts = first_seen_at or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    pitch_angle = _build_pitch_angle(lead, matched_tags, priority)

    return LeadItem(
        id=url_hash[:12],
        title=lead.title,
        source=lead.source,
        url=lead.url,
        published_at=lead.published_at,
        summary=lead.summary,
        budget_hint=lead.budget_hint,
        matched_tags=matched_tags,
        score=score,
        priority=priority,
        pitch_angle=pitch_angle,
        first_seen_at=seen_ts,
    )


async def enrich_lead_with_llm(
    lead: LeadItem,
    api_key: str | None = None,
    min_alert_score: int = 75,
    client: httpx.AsyncClient | None = None,
) -> LeadItem:
    """Optionally refine a scored lead using Gemini 2.5 Flash with graceful fallback."""
    resolved_key = (api_key if api_key is not None else os.getenv("GEMINI_API_KEY", "")).strip()
    if not resolved_key:
        return lead

    endpoint = (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        "gemini-2.5-flash:generateContent"
    )
    headers = {"x-goog-api-key": resolved_key}
    prompt = (
        "You are a B2B freelance engineering strategist. Given this project lead, return ONLY valid JSON "
        'with keys "score_delta" (integer between -10 and 10) and "pitch_angle" (one concise outreach sentence).\n'
        f"Title: {lead.title}\n"
        f"Budget: {lead.budget_hint or 'Unspecified'}\n"
        f"Summary: {lead.summary}\n"
        f"Current score: {lead.score}, tags: {', '.join(lead.matched_tags)}"
    )
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"responseMimeType": "application/json", "temperature": 0.2},
    }

    try:
        if client is not None:
            resp = await client.post(endpoint, json=payload, headers=headers)
        else:
            async with httpx.AsyncClient(timeout=10.0) as local_client:
                resp = await local_client.post(endpoint, json=payload, headers=headers)
        resp.raise_for_status()
        body = resp.json()
        text = body["candidates"][0]["content"]["parts"][0]["text"]
        parsed = json.loads(text)
    except (httpx.HTTPError, KeyError, IndexError, ValueError, TypeError):
        return lead

    if not isinstance(parsed, dict):
        return lead

    delta_raw = parsed.get("score_delta", 0)
    if isinstance(delta_raw, bool):
        delta = 0
    else:
        try:
            delta = max(-10, min(10, int(delta_raw)))
        except (TypeError, ValueError):
            delta = 0

    new_score = max(0, min(100, lead.score + delta))
    new_pitch = str(parsed.get("pitch_angle") or "").strip() or lead.pitch_angle

    priority: Literal["HIGH", "MEDIUM", "LOW"]
    if new_score >= min_alert_score:
        priority = "HIGH"
    elif new_score >= 45:
        priority = "MEDIUM"
    else:
        priority = "LOW"

    return lead.model_copy(
        update={
            "score": new_score,
            "priority": priority,
            "pitch_angle": new_pitch,
        }
    )
