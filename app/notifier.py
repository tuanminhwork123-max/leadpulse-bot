from __future__ import annotations

import csv
import io
import os
from typing import Any

import httpx

from app.models import LeadItem

_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def _escape_md(text: str) -> str:
    """Escape minimal Markdown control chars that could break Telegram parsing."""
    return (text or "").replace("_", "\\_").replace("*", "\\*").replace("`", "\\`")


def format_telegram_message(lead: LeadItem) -> str:
    """Render a crisp Telegram Markdown alert card for a scored lead."""
    badge = "HIGH-INTENT" if lead.priority == "HIGH" else lead.priority
    tags = ", ".join(f"#{t.replace(' ', '_')}" for t in lead.matched_tags) or "#general"
    budget = lead.budget_hint or "Not disclosed"

    lines = [
        f"*{badge} LEAD | Score {lead.score}/100*",
        f"*{_escape_md(lead.title)}*",
        "",
        f"Source: `{lead.source}`",
        f"Budget: `{budget}`",
        f"Signals: {tags}",
        f"Pitch Angle: {_escape_md(lead.pitch_angle)}",
        f"URL: {lead.url}",
    ]
    return "\n".join(lines)


async def dispatch_alert(
    lead: LeadItem,
    telegram_token: str | None = None,
    chat_id: str | None = None,
    webhook_url: str | None = None,
) -> dict[str, Any]:
    """Dispatch a lead alert to Telegram Bot API or Webhook, or return a dry-run preview."""
    token = (
        telegram_token
        if telegram_token is not None
        else os.getenv("TELEGRAM_BOT_TOKEN", "")
    ).strip()
    target_chat = (
        chat_id if chat_id is not None else os.getenv("TELEGRAM_CHAT_ID", "")
    ).strip()
    hook = (
        webhook_url if webhook_url is not None else os.getenv("WEBHOOK_URL", "")
    ).strip()

    preview = format_telegram_message(lead)

    if token and target_chat:
        api_url = f"https://api.telegram.org/bot{token}/sendMessage"
        payload = {
            "chat_id": target_chat,
            "text": preview,
            "parse_mode": "Markdown",
            "disable_web_page_preview": True,
        }
        try:
            async with httpx.AsyncClient(timeout=8.0) as client:
                resp = await client.post(api_url, json=payload)
            if 200 <= resp.status_code < 300:
                return {
                    "channel": "telegram",
                    "mode": "live",
                    "status": "sent",
                    "http_status": resp.status_code,
                    "payload_preview": preview,
                }
            return {
                "channel": "telegram",
                "mode": "live",
                "status": f"failed_http_{resp.status_code}",
                "http_status": resp.status_code,
                "payload_preview": preview,
            }
        except httpx.HTTPError:
            return {
                "channel": "telegram",
                "mode": "live",
                "status": "failed_network",
                "http_status": None,
                "payload_preview": preview,
            }

    if hook:
        webhook_payload = {
            "event": "lead.high_intent",
            "lead": lead.model_dump(),
            "message": preview,
        }
        try:
            async with httpx.AsyncClient(timeout=8.0) as client:
                resp = await client.post(hook, json=webhook_payload)
            if 200 <= resp.status_code < 300:
                return {
                    "channel": "webhook",
                    "mode": "live",
                    "status": "sent",
                    "http_status": resp.status_code,
                    "payload_preview": preview,
                }
            return {
                "channel": "webhook",
                "mode": "live",
                "status": f"failed_http_{resp.status_code}",
                "http_status": resp.status_code,
                "payload_preview": preview,
            }
        except httpx.HTTPError:
            return {
                "channel": "webhook",
                "mode": "live",
                "status": "failed_network",
                "http_status": None,
                "payload_preview": preview,
            }

    return {
        "channel": "telegram",
        "mode": "dry_run_preview",
        "status": "preview_ready",
        "http_status": None,
        "payload_preview": preview,
    }


def _sanitize_csv_cell(value: Any) -> str:
    """Neutralize spreadsheet formula injection (CSV/Excel/Google Sheets)."""
    text = "" if value is None else str(value)
    if not text:
        return ""
    if text.startswith(_FORMULA_PREFIXES) or text.lstrip().startswith(("=", "+", "-", "@")):
        return f"'{text}"
    return text


def export_leads_csv(leads: list[LeadItem]) -> str:
    """Export scored leads to RFC-4180 formula-safe CSV."""
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\r\n")
    writer.writerow(
        [
            "id",
            "priority",
            "score",
            "title",
            "source",
            "budget_hint",
            "matched_tags",
            "pitch_angle",
            "url",
            "published_at",
            "first_seen_at",
        ]
    )
    for lead in leads:
        writer.writerow(
            [
                _sanitize_csv_cell(lead.id),
                _sanitize_csv_cell(lead.priority),
                lead.score,
                _sanitize_csv_cell(lead.title),
                _sanitize_csv_cell(lead.source),
                _sanitize_csv_cell(lead.budget_hint),
                _sanitize_csv_cell(", ".join(lead.matched_tags)),
                _sanitize_csv_cell(lead.pitch_angle),
                _sanitize_csv_cell(lead.url),
                _sanitize_csv_cell(lead.published_at),
                _sanitize_csv_cell(lead.first_seen_at),
            ]
        )
    return buffer.getvalue()
