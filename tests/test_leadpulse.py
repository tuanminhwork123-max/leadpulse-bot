from __future__ import annotations

import csv
import io
import json
from pathlib import Path

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from app.main import create_app
from app.models import LeadItem, RawLead, ScoringProfile
from app.notifier import dispatch_alert, export_leads_csv, format_telegram_message
from app.scorer import enrich_lead_with_llm, normalize_url, score_lead_deterministic
from app.scraper import (
    FIXTURES_DIR,
    MAX_REMOTE_RESPONSE_BYTES,
    collect_all_sources,
    parse_html_board,
    parse_json_feed,
    parse_rss_xml,
)
from app.storage import LeadStore


@pytest.fixture(autouse=True)
def _isolate_live_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    """Ensure local .env credentials never trigger live HTTP calls during tests."""
    for var in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "WEBHOOK_URL", "GEMINI_API_KEY"):
        monkeypatch.delenv(var, raising=False)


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


def test_parse_atom_feed_prefers_alternate_link_and_ignores_non_entry() -> None:
    atom_xml = """<?xml version="1.0" encoding="utf-8"?>
    <feed xmlns="http://www.w3.org/2005/Atom">
      <title>Atom Jobs</title>
      <subentry>
        <title>Should Be Ignored</title>
        <link href="https://example.com/ignored"/>
      </subentry>
      <entry>
        <title>First Alternate Entry</title>
        <link rel="alternate" href="https://example.com/jobs/first"/>
        <link rel="replies" href="https://example.com/jobs/first/comments"/>
        <link rel="enclosure" href="https://example.com/jobs/first.png"/>
        <updated>2026-12-18T10:00:00Z</updated>
        <summary>Build FastAPI automation pipeline.</summary>
      </entry>
      <entry>
        <title>Enclosure Before Alternate</title>
        <link rel="enclosure" href="https://example.com/jobs/second.png"/>
        <link rel="alternate" href="https://example.com/jobs/second"/>
        <published>2026-12-18T11:00:00Z</published>
      </entry>
    </feed>"""

    leads = parse_rss_xml(atom_xml, "Atom Jobs")
    assert len(leads) == 2
    assert leads[0].title == "First Alternate Entry"
    assert leads[0].url == "https://example.com/jobs/first"
    assert leads[1].title == "Enclosure Before Alternate"
    assert leads[1].url == "https://example.com/jobs/second"


@pytest.mark.anyio
async def test_remote_feed_blocks_ssrf_redirects_and_oversized_responses(tmp_path: Path) -> None:
    small_rss = """<?xml version="1.0"?>
    <rss version="2.0"><channel>
      <item><title>Remote FastAPI Job</title><link>https://example.com/remote-fastapi</link></item>
    </channel></rss>"""

    with respx.mock(assert_all_called=False) as mock_router:
        loopback_route = mock_router.get("http://127.0.0.1:8000/api/leads").mock(
            return_value=httpx.Response(200, text=small_rss)
        )
        redirect_route = mock_router.get("https://93.184.216.34/redirect").mock(
            return_value=httpx.Response(302, headers={"Location": "http://127.0.0.1:8000/api/leads"})
        )
        oversized_route = mock_router.get("https://93.184.216.34/huge.xml").mock(
            return_value=httpx.Response(200, text="x" * (MAX_REMOTE_RESPONSE_BYTES + 1024))
        )
        valid_route = mock_router.get("https://93.184.216.34/feed.xml").mock(
            return_value=httpx.Response(
                200,
                text=small_rss,
                headers={"Content-Type": "application/xml; charset=utf8mb4"},
            )
        )

        leads = await collect_all_sources(
            custom_rss_urls=[
                "http://127.0.0.1:8000/api/leads",
                "http://10.0.0.1/internal",
                "http://169.254.169.254/latest/meta-data/",
                "http://[::1]/secret",
                "file:///etc/passwd",
                "https://job[1].example.com/feed.xml",
                "https://93.184.216.34/redirect",
                "https://93.184.216.34/huge.xml",
                "https://93.184.216.34/feed.xml",
            ],
            include_fixtures=False,
        )

    assert loopback_route.call_count == 0
    assert redirect_route.call_count == 1
    assert oversized_route.call_count == 1
    assert valid_route.call_count == 1
    assert len(leads) == 1
    assert leads[0].title == "Remote FastAPI Job"

    # API rejects >10 custom URLs
    app = create_app(db_path=tmp_path / "urlcap.db", auto_seed=False)
    with TestClient(app) as client:
        too_many = [f"https://93.184.216.34/feed-{i}.xml" for i in range(11)]
        res = client.post("/api/scan", json={"include_fixtures": False, "custom_rss_urls": too_many})
        assert res.status_code == 422


def test_budget_parser_handles_bare_comma_and_duplicate_negative_keywords(tmp_path: Path) -> None:
    raw = RawLead(
        title="Python Automation Script",
        source="Remote Feed",
        url="https://example.com/jobs/comma-budget",
        published_at="2026-12-18T10:00:00Z",
        summary="Build a WordPress helper script in Python.",
        budget_hint="Budget: $, negotiable",
    )
    single_neg = ScoringProfile(target_keywords=["python"], negative_keywords=["wordpress"])
    dup_neg = ScoringProfile(target_keywords=["python"], negative_keywords=["wordpress", "WordPress"])

    scored_once = score_lead_deterministic(raw, single_neg)
    scored_dup = score_lead_deterministic(raw, dup_neg)
    assert scored_once.score == scored_dup.score

    store = LeadStore(tmp_path / "dedup_profile.db")
    saved = store.save_profile(
        ScoringProfile(
            target_keywords=["Python", "python", "fastapi"],
            negative_keywords=["WordPress", "wordpress", "unpaid"],
            min_alert_score=75,
        )
    )
    assert saved.target_keywords == ["python", "fastapi"]
    assert saved.negative_keywords == ["wordpress", "unpaid"]


@pytest.mark.anyio
async def test_telegram_html_escaping_handles_brackets_underscores_and_backticks() -> None:
    lead = LeadItem(
        id="esc001",
        title="[Remote] Python & <AI> Scraper",
        source="Board `v2` <beta>",
        url="https://example.com/job_42?a=1&b=2",
        published_at="2026-12-18T10:00:00Z",
        summary="Build a scraper.",
        budget_hint="$3,000 `fixed`",
        matched_tags=["machine learning", "fastapi"],
        score=88,
        priority="HIGH",
        pitch_angle="Offer <fast> & reliable [Python] pipeline.",
        first_seen_at="2026-12-18T10:01:00Z",
    )

    rendered = format_telegram_message(lead)
    assert "<b>[Remote] Python &amp; &lt;AI&gt; Scraper</b>" in rendered
    assert "#machine_learning" in rendered
    assert "https://example.com/job_42?a=1&amp;b=2" in rendered
    assert "<code>Board `v2` &lt;beta&gt;</code>" in rendered

    with respx.mock(assert_all_called=True) as mock_router:
        route = mock_router.post("https://api.telegram.org/botHTML_TOKEN/sendMessage").mock(
            return_value=httpx.Response(200, json={"ok": True, "result": {"message_id": 7}})
        )
        res = await dispatch_alert(lead, telegram_token="HTML_TOKEN", chat_id="555", webhook_url="")

    assert res["status"] == "sent"
    sent_payload = json.loads(route.calls[0].request.read().decode("utf-8"))
    assert sent_payload["parse_mode"] == "HTML"
    assert "&lt;AI&gt;" in sent_payload["text"]


@pytest.mark.anyio
async def test_enrich_lead_with_llm_header_auth_and_non_dict_fallback() -> None:
    lead = LeadItem(
        id="llm001",
        title="FastAPI Automation Lead",
        source="Remote AI RSS",
        url="https://example.com/llm-lead",
        published_at="2026-12-18T10:00:00Z",
        summary="Build a Python workflow.",
        budget_hint="$3,000 fixed",
        matched_tags=["fastapi", "automation"],
        score=70,
        priority="MEDIUM",
        pitch_angle="Original pitch.",
        first_seen_at="2026-12-18T10:01:00Z",
    )
    endpoint = "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent"

    # Valid JSON dict updates score, priority, and pitch using header auth
    with respx.mock(assert_all_called=True) as mock_router:
        route = mock_router.post(endpoint).mock(
            return_value=httpx.Response(
                200,
                json={
                    "candidates": [
                        {
                            "content": {
                                "parts": [
                                    {
                                        "text": json.dumps(
                                            {
                                                "score_delta": 8,
                                                "pitch_angle": "Refined Gemini pitch.",
                                            }
                                        )
                                    }
                                ]
                            }
                        }
                    ]
                },
            )
        )
        enriched = await enrich_lead_with_llm(lead, api_key="SECRET_GEMINI_KEY", min_alert_score=75)

    assert route.calls[0].request.headers.get("x-goog-api-key") == "SECRET_GEMINI_KEY"
    assert "key=" not in str(route.calls[0].request.url)
    assert enriched.score == 78
    assert enriched.priority == "HIGH"
    assert enriched.pitch_angle == "Refined Gemini pitch."

    # Non-dict JSON (list / null) falls back cleanly without crashing
    for bad_json_text in ('[{"score_delta": 5}]', "null"):
        with respx.mock(assert_all_called=True) as mock_router:
            mock_router.post(endpoint).mock(
                return_value=httpx.Response(
                    200,
                    json={"candidates": [{"content": {"parts": [{"text": bad_json_text}]}}]},
                )
            )
            fallback = await enrich_lead_with_llm(lead, api_key="SECRET_GEMINI_KEY", min_alert_score=75)
        assert fallback == lead


def test_llm_enrichment_skips_duplicates_on_repeat_scan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "TEST_GEMINI_KEY")

    endpoint = "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent"
    app = create_app(db_path=tmp_path / "llm_dedup.db", auto_seed=False)

    with respx.mock(assert_all_called=False) as mock_router:
        gemini_route = mock_router.post(endpoint).mock(
            return_value=httpx.Response(
                200,
                json={
                    "candidates": [
                        {
                            "content": {
                                "parts": [
                                    {
                                        "text": json.dumps(
                                            {"score_delta": 3, "pitch_angle": "Enriched once."}
                                        )
                                    }
                                ]
                            }
                        }
                    ]
                },
            )
        )
        with TestClient(app) as client:
            first = client.post("/api/scan", json={"include_fixtures": True, "use_llm": True})
            assert first.status_code == 200
            first_calls = gemini_route.call_count
            assert first_calls > 0

            second = client.post("/api/scan", json={"include_fixtures": True, "use_llm": True})
            assert second.status_code == 200
            assert second.json()["new_count"] == 0
            assert gemini_route.call_count == first_calls


def test_auto_seed_never_dispatches_live_alerts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "LIVE_BOT_TOKEN")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "123456")
    monkeypatch.setenv("WEBHOOK_URL", "https://hooks.example.com/alerts")

    with respx.mock(assert_all_called=False) as mock_router:
        tg_route = mock_router.post("https://api.telegram.org/botLIVE_BOT_TOKEN/sendMessage").mock(
            return_value=httpx.Response(200, json={"ok": True})
        )
        hook_route = mock_router.post("https://hooks.example.com/alerts").mock(
            return_value=httpx.Response(200, json={"ok": True})
        )

        app = create_app(db_path=tmp_path / "autoseed.db", auto_seed=True)
        with TestClient(app) as client:
            alerts_res = client.get("/api/alerts")
            assert alerts_res.status_code == 200
            alerts = alerts_res.json()["alerts"]
            assert len(alerts) >= 5
            assert all(a["mode"] == "dry_run_preview" for a in alerts)

    assert tg_route.call_count == 0
    assert hook_route.call_count == 0


def test_malformed_bracketed_url_does_not_crash_scoring() -> None:
    bad_url = "https://job[1].example.com/post"
    assert normalize_url(bad_url) == bad_url.lower()
    raw = RawLead(
        title="FastAPI Automation Job",
        source="Remote Feed",
        url=bad_url,
        published_at="2026-12-18T10:00:00Z",
        summary="Python FastAPI workflow.",
        budget_hint="$3,000 fixed",
    )
    scored = score_lead_deterministic(raw, ScoringProfile())
    assert len(scored.id) == 12
    assert scored.url == bad_url
