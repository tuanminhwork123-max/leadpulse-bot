from __future__ import annotations

import csv
import io
from pathlib import Path

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from app.main import create_app
from app.models import LeadItem, RawLead, ScoringProfile
from app.notifier import dispatch_alert, export_leads_csv
from app.scorer import score_lead_deterministic
from app.scraper import FIXTURES_DIR, parse_html_board, parse_json_feed, parse_rss_xml


def test_parse_rss_xml_fixture_and_malformed_handling() -> None:
    xml_text = (FIXTURES_DIR / "remote_ai_rss.xml").read_text(encoding="utf-8")
    leads = parse_rss_xml(xml_text, "Remote AI RSS")
    assert len(leads) == 5
    assert all(lead.source == "Remote AI RSS" for lead in leads)
    assert any("OCR" in lead.title for lead in leads)

    # Malformed XML returns empty list cleanly
    assert parse_rss_xml("<rss><channel><item><title>Broken", "Broken Feed") == []

    # Incomplete items missing link or title are skipped cleanly
    partial_xml = """<?xml version="1.0"?>
    <rss version="2.0"><channel>
      <item><title>No Link Entry</title><description>Missing link</description></item>
      <item><link>https://example.com/no-title</link></item>
      <item><title>Valid Entry</title><link>https://example.com/valid</link></item>
    </channel></rss>"""
    parsed = parse_rss_xml(partial_xml, "Partial")
    assert len(parsed) == 1
    assert parsed[0].title == "Valid Entry"


def test_parse_html_board_fixture_and_missing_optional_fields() -> None:
    html_text = (FIXTURES_DIR / "b2b_automation_board.html").read_text(encoding="utf-8")
    leads = parse_html_board(html_text, "B2B Automation Board")
    assert len(leads) == 4
    assert leads[0].budget_hint == "$5,200 fixed"

    minimal_html = """
    <article class="listing">
      <h2><a href="https://example.com/minimal">Minimal Automation Lead</a></h2>
    </article>
    <article class="listing">
      <h2>No Anchor Tag</h2>
    </article>
    """
    parsed = parse_html_board(minimal_html, "Minimal Board")
    assert len(parsed) == 1
    assert parsed[0].title == "Minimal Automation Lead"
    assert parsed[0].budget_hint == ""
    assert parsed[0].summary == ""


def test_parse_json_feed_fixture_and_malformed_handling() -> None:
    json_text = (FIXTURES_DIR / "startup_rfp_feed.json").read_text(encoding="utf-8")
    leads = parse_json_feed(json_text, "Startup RFP Feed")
    assert len(leads) == 4
    assert any("Claims OCR" in lead.title for lead in leads)

    assert parse_json_feed("{invalid json", "Bad JSON") == []
    mixed_json = '{"items": ["not-a-dict", {"title": "Missing URL"}, {"title": "Good RFP", "url": "https://example.com/rfp"}]}'
    parsed = parse_json_feed(mixed_json, "Mixed")
    assert len(parsed) == 1
    assert parsed[0].title == "Good RFP"


def test_deterministic_scoring_high_vs_low_negative_keywords() -> None:
    profile = ScoringProfile()

    high_raw = RawLead(
        title="FastAPI PDF OCR Automation Microservice",
        source="Remote AI RSS",
        url="https://example.com/jobs/high-intent",
        published_at="2026-12-18T10:00:00Z",
        summary="Build a Python automation workflow with OCR and PDF parsing for B2B invoices.",
        budget_hint="$5,000 fixed",
    )
    low_raw = RawLead(
        title="Unpaid WordPress Blog Theme Edits",
        source="B2B Board",
        url="https://example.com/jobs/low-noise",
        published_at="2026-12-18T10:00:00Z",
        summary="Looking for an unpaid volunteer to update WordPress Elementor pages.",
        budget_hint="Unpaid",
    )

    high_scored = score_lead_deterministic(high_raw, profile)
    low_scored = score_lead_deterministic(low_raw, profile)

    assert high_scored.priority == "HIGH"
    assert high_scored.score >= profile.min_alert_score
    assert {"fastapi", "ocr", "pdf", "automation"}.issubset(set(high_scored.matched_tags))
    assert len(high_scored.pitch_angle) > 20

    assert low_scored.priority == "LOW"
    assert low_scored.score < 45


def test_sqlite_deduplication_across_consecutive_scans(tmp_path: Path) -> None:
    app = create_app(db_path=tmp_path / "dedup.db", auto_seed=False)
    with TestClient(app) as client:
        first = client.post("/api/scan", json={"include_fixtures": True})
        assert first.status_code == 200
        first_data = first.json()
        assert first_data["fetched_count"] >= 12
        assert first_data["new_count"] >= 10
        assert first_data["duplicate_count"] == 0
        assert first_data["high_priority_count"] >= 5
        assert first_data["alerts_queued"] == first_data["high_priority_count"]

        second = client.post("/api/scan", json={"include_fixtures": True})
        assert second.status_code == 200
        second_data = second.json()
        assert second_data["new_count"] == 0
        assert second_data["duplicate_count"] >= 10
        assert second_data["alerts_queued"] == 0


def test_update_profile_rescores_existing_leads(tmp_path: Path) -> None:
    app = create_app(db_path=tmp_path / "profile.db", auto_seed=True)
    with TestClient(app) as client:
        before = client.get("/api/leads", params={"q": "React"}).json()["leads"]
        assert len(before) == 1
        assert before[0]["priority"] == "LOW"

        # Update scoring profile to target React/TypeScript/SaaS dashboards
        update_res = client.put(
            "/api/profile",
            json={
                "target_keywords": ["react", "typescript", "dashboard", "saas", "api", "frontend"],
                "negative_keywords": ["unpaid"],
                "min_alert_score": 70,
            },
        )
        assert update_res.status_code == 200
        assert update_res.json()["rescored_count"] >= 12

        after = client.get("/api/leads", params={"q": "React"}).json()["leads"]
        assert len(after) == 1
        assert after[0]["score"] > before[0]["score"]
        assert after[0]["priority"] == "HIGH"


@pytest.mark.anyio
async def test_telegram_notifier_sends_valid_payload_on_200() -> None:
    lead = LeadItem(
        id="abc123def456",
        title="FastAPI OCR Invoice Bot",
        source="Remote AI RSS",
        url="https://example.com/ocr-bot",
        published_at="2026-12-18T10:00:00Z",
        summary="Parse PDF invoices via FastAPI.",
        budget_hint="$4,000 fixed",
        matched_tags=["fastapi", "ocr", "pdf"],
        score=92,
        priority="HIGH",
        pitch_angle="Offer a production FastAPI PDF/OCR pipeline.",
        first_seen_at="2026-12-18T10:01:00Z",
    )

    with respx.mock(assert_all_called=True) as mock_router:
        route = mock_router.post("https://api.telegram.org/botTEST_TOKEN/sendMessage").mock(
            return_value=httpx.Response(200, json={"ok": True, "result": {"message_id": 42}})
        )
        result = await dispatch_alert(
            lead,
            telegram_token="TEST_TOKEN",
            chat_id="99887766",
            webhook_url="",
        )

    assert route.called
    sent_json = route.calls[0].request.read().decode("utf-8")
    assert '"chat_id":"99887766"' in sent_json.replace(" ", "")
    assert "FastAPI OCR Invoice Bot" in sent_json
    assert result["channel"] == "telegram"
    assert result["mode"] == "live"
    assert result["status"] == "sent"
    assert result["http_status"] == 200


@pytest.mark.anyio
async def test_telegram_notifier_degrades_cleanly_on_401_500_and_dry_run() -> None:
    lead = LeadItem(
        id="xyz789abc012",
        title="Async Scraper Pipeline",
        source="Startup RFP Feed",
        url="https://example.com/scraper",
        published_at="2026-12-18T10:00:00Z",
        summary="Scrape and dedup leads.",
        budget_hint="$3,000 fixed",
        matched_tags=["scraper"],
        score=85,
        priority="HIGH",
        pitch_angle="Pitch async httpx scraper with SQLite dedup.",
        first_seen_at="2026-12-18T10:01:00Z",
    )

    # HTTP 401 unauthorized
    with respx.mock(assert_all_called=True) as mock_router:
        mock_router.post("https://api.telegram.org/botBAD_TOKEN/sendMessage").mock(
            return_value=httpx.Response(401, json={"ok": False, "description": "Unauthorized"})
        )
        res_401 = await dispatch_alert(lead, telegram_token="BAD_TOKEN", chat_id="123", webhook_url="")
    assert res_401["status"] == "failed_http_401"
    assert res_401["http_status"] == 401

    # HTTP 500 server error
    with respx.mock(assert_all_called=True) as mock_router:
        mock_router.post("https://api.telegram.org/botERR_TOKEN/sendMessage").mock(
            return_value=httpx.Response(500, text="Internal Server Error")
        )
        res_500 = await dispatch_alert(lead, telegram_token="ERR_TOKEN", chat_id="123", webhook_url="")
    assert res_500["status"] == "failed_http_500"
    assert res_500["http_status"] == 500

    # Dry-run preview when credentials are absent
    res_dry = await dispatch_alert(lead, telegram_token="", chat_id="", webhook_url="")
    assert res_dry["mode"] == "dry_run_preview"
    assert res_dry["status"] == "preview_ready"
    assert "Async Scraper Pipeline" in res_dry["payload_preview"]


def test_csv_export_neutralizes_formula_injection() -> None:
    malicious_leads = [
        LeadItem(
            id="inj001",
            title="=cmd|' /C calc'!A0",
            source="+HYPERLINK(\"http://evil.example\")",
            url="https://example.com/safe-url",
            published_at="2026-12-18T10:00:00Z",
            summary="Test injection",
            budget_hint="-2+3+cmd|' /C calc'!A0",
            matched_tags=["python"],
            score=80,
            priority="HIGH",
            pitch_angle="@SUM(1+1)*cmd|' /C calc'!A0",
            first_seen_at="2026-12-18T10:01:00Z",
        )
    ]

    csv_output = export_leads_csv(malicious_leads)
    rows = list(csv.reader(io.StringIO(csv_output)))
    assert len(rows) == 2
    header, data_row = rows[0], rows[1]
    row_map = dict(zip(header, data_row))

    assert row_map["title"].startswith("'=")
    assert row_map["source"].startswith("'+")
    assert row_map["budget_hint"].startswith("'-")
    assert row_map["pitch_angle"].startswith("'@")


def test_health_and_filtered_high_leads_endpoints(tmp_path: Path) -> None:
    app = create_app(db_path=tmp_path / "api.db", auto_seed=True)
    with TestClient(app) as client:
        health = client.get("/api/health")
        assert health.status_code == 200
        health_data = health.json()
        assert health_data["status"] == "ok"
        assert health_data["stats"]["total_leads"] >= 12

        high_res = client.get("/api/leads", params={"priority": "HIGH"})
        assert high_res.status_code == 200
        high_leads = high_res.json()["leads"]
        assert len(high_leads) >= 5
        assert all(item["priority"] == "HIGH" for item in high_leads)

        csv_res = client.get("/api/export/csv", params={"priority": "HIGH"})
        assert csv_res.status_code == 200
        assert "text/csv" in csv_res.headers["content-type"]
        assert "pitch_angle" in csv_res.text
