from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


DEFAULT_TARGET_KEYWORDS: list[str] = [
    "python",
    "fastapi",
    "ocr",
    "automation",
    "pdf",
    "scraper",
    "webhook",
    "telegram",
    "llm",
    "ai",
]

DEFAULT_NEGATIVE_KEYWORDS: list[str] = [
    "unpaid",
    "wordpress",
    "volunteer",
    "elementor",
    "equity only",
]


class ScoringProfile(BaseModel):
    target_keywords: list[str] = Field(default_factory=lambda: list(DEFAULT_TARGET_KEYWORDS))
    negative_keywords: list[str] = Field(default_factory=lambda: list(DEFAULT_NEGATIVE_KEYWORDS))
    min_alert_score: int = Field(default=75, ge=1, le=100)


class RawLead(BaseModel):
    title: str
    source: str
    url: str
    published_at: str
    summary: str
    budget_hint: str = ""


class LeadItem(BaseModel):
    id: str
    title: str
    source: str
    url: str
    published_at: str
    summary: str
    budget_hint: str
    matched_tags: list[str]
    score: int = Field(ge=0, le=100)
    priority: Literal["HIGH", "MEDIUM", "LOW"]
    pitch_angle: str
    first_seen_at: str


class ScanResult(BaseModel):
    fetched_count: int
    new_count: int
    duplicate_count: int
    high_priority_count: int
    alerts_queued: int


class AlertRecord(BaseModel):
    id: int
    lead_id: str
    lead_title: str
    score: int
    channel: str
    mode: str
    status: str
    payload_preview: str
    created_at: str


class ScanRequest(BaseModel):
    custom_rss_urls: list[str] = Field(default_factory=list, max_length=10)
    include_fixtures: bool = True
    use_llm: bool = False


class NotifyTestRequest(BaseModel):
    lead_id: str | None = None
