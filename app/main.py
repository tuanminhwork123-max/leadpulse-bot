from __future__ import annotations

import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
from fastapi import Body, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles

try:
    from dotenv import load_dotenv
except ImportError:  # pragma: no cover
    load_dotenv = None

if load_dotenv is not None:
    load_dotenv()

from app.models import (
    LeadItem,
    NotifyTestRequest,
    ScanRequest,
    ScanResult,
    ScoringProfile,
)
from app.notifier import dispatch_alert, export_leads_csv
from app.scorer import enrich_lead_with_llm, score_lead_deterministic
from app.scraper import collect_all_sources
from app.storage import LeadStore

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
DEFAULT_DB_PATH = BASE_DIR.parent / "data" / "leads.db"


async def run_pipeline_scan(
    store: LeadStore,
    custom_rss_urls: list[str] | None = None,
    include_fixtures: bool = True,
    use_llm: bool = False,
    allow_live_alerts: bool = True,
) -> ScanResult:
    """Execute end-to-end scrape -> score -> SQLite deduplicate -> optional LLM enrich -> alert dispatch."""
    profile = store.get_profile()
    raw_leads = await collect_all_sources(
        custom_rss_urls=custom_rss_urls,
        include_fixtures=include_fixtures,
    )

    scored_leads = [score_lead_deterministic(raw, profile) for raw in raw_leads]
    new_leads, duplicate_count = store.upsert_leads(scored_leads)

    if use_llm and any(lead.priority in ("HIGH", "MEDIUM") for lead in new_leads):
        enriched_new: list[LeadItem] = []
        async with httpx.AsyncClient(timeout=10.0) as llm_client:
            for lead in new_leads:
                if lead.priority in ("HIGH", "MEDIUM"):
                    updated = await enrich_lead_with_llm(
                        lead,
                        min_alert_score=profile.min_alert_score,
                        client=llm_client,
                    )
                    if updated != lead:
                        store.update_lead_scoring(updated)
                    enriched_new.append(updated)
                else:
                    enriched_new.append(lead)
        new_leads = enriched_new

    high_new = [lead for lead in new_leads if lead.priority == "HIGH"]
    alerts_queued = 0
    for lead in high_new:
        if allow_live_alerts:
            dispatch = await dispatch_alert(lead)
        else:
            dispatch = await dispatch_alert(
                lead,
                telegram_token="",
                chat_id="",
                webhook_url="",
            )
        store.record_alert(
            lead_id=lead.id,
            lead_title=lead.title,
            score=lead.score,
            channel=dispatch["channel"],
            mode=dispatch["mode"],
            status=dispatch["status"],
            payload_preview=dispatch["payload_preview"],
        )
        alerts_queued += 1

    return ScanResult(
        fetched_count=len(raw_leads),
        new_count=len(new_leads),
        duplicate_count=duplicate_count,
        high_priority_count=len(high_new),
        alerts_queued=alerts_queued,
    )


def create_app(
    db_path: Path | str | None = None,
    auto_seed: bool | None = None,
) -> FastAPI:
    resolved_db = Path(
        db_path
        if db_path is not None
        else os.getenv("LEADPULSE_DB_PATH", str(DEFAULT_DB_PATH))
    )
    should_auto_seed = (
        auto_seed
        if auto_seed is not None
        else os.getenv("LEADPULSE_AUTO_SEED", "1").strip().lower() not in {"0", "false", "no"}
    )

    @asynccontextmanager
    async def lifespan(application: FastAPI):
        store = LeadStore(resolved_db)
        application.state.store = store
        if should_auto_seed and store.get_stats()["total_leads"] == 0:
            await run_pipeline_scan(
                store,
                include_fixtures=True,
                use_llm=False,
                allow_live_alerts=False,
            )
        yield

    application = FastAPI(
        title="LeadPulse Automator",
        description="Async Multi-Source Opportunity & Lead Scraper, Hybrid Scorer, SQLite Deduplication, and Telegram Alert Pipeline",
        version="1.0.0",
        lifespan=lifespan,
    )

    if STATIC_DIR.exists():
        application.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    def _get_store(request: Request) -> LeadStore:
        store = getattr(request.app.state, "store", None)
        if store is None:
            store = LeadStore(resolved_db)
            request.app.state.store = store
        return store

    @application.get("/", include_in_schema=False)
    async def serve_dashboard() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    @application.get("/api/health")
    async def health(request: Request) -> dict[str, Any]:
        store = _get_store(request)
        return {
            "status": "ok",
            "service": "leadpulse-automator",
            "stats": store.get_stats(),
        }

    @application.get("/api/leads")
    async def get_leads(
        request: Request,
        priority: str | None = Query(default=None),
        q: str | None = Query(default=None),
    ) -> dict[str, Any]:
        store = _get_store(request)
        leads = store.list_leads(priority=priority, query=q)
        return {
            "leads": [lead.model_dump() for lead in leads],
            "count": len(leads),
            "stats": store.get_stats(),
        }

    @application.post("/api/scan", response_model=ScanResult)
    async def trigger_scan(
        request: Request,
        payload: ScanRequest | None = Body(default=None),
    ) -> ScanResult:
        store = _get_store(request)
        req = payload or ScanRequest()
        return await run_pipeline_scan(
            store,
            custom_rss_urls=req.custom_rss_urls,
            include_fixtures=req.include_fixtures,
            use_llm=req.use_llm,
        )

    @application.get("/api/profile", response_model=ScoringProfile)
    async def get_profile(request: Request) -> ScoringProfile:
        store = _get_store(request)
        return store.get_profile()

    @application.put("/api/profile")
    async def update_profile(
        request: Request,
        profile: ScoringProfile,
    ) -> dict[str, Any]:
        store = _get_store(request)
        saved = store.save_profile(profile)
        rescored = store.rescore_all(saved)
        return {
            "profile": saved.model_dump(),
            "rescored_count": len(rescored),
            "stats": store.get_stats(),
        }

    @application.get("/api/alerts")
    async def get_alerts(
        request: Request,
        limit: int = Query(default=25, ge=1, le=100),
    ) -> dict[str, Any]:
        store = _get_store(request)
        alerts = store.list_alerts(limit=limit)
        return {
            "alerts": [alert.model_dump() for alert in alerts],
            "count": len(alerts),
        }

    @application.post("/api/notify/test")
    async def send_test_notification(
        request: Request,
        payload: NotifyTestRequest | None = Body(default=None),
    ) -> dict[str, Any]:
        store = _get_store(request)
        req = payload or NotifyTestRequest()

        lead: LeadItem | None = None
        if req.lead_id:
            lead = store.get_lead(req.lead_id)
            if lead is None:
                raise HTTPException(status_code=404, detail="Lead not found")
        else:
            leads = store.list_leads()
            if not leads:
                raise HTTPException(status_code=404, detail="No leads available to notify")
            lead = leads[0]

        dispatch = await dispatch_alert(lead)
        record = store.record_alert(
            lead_id=lead.id,
            lead_title=lead.title,
            score=lead.score,
            channel=dispatch["channel"],
            mode=dispatch["mode"],
            status=dispatch["status"],
            payload_preview=dispatch["payload_preview"],
        )
        return {
            "alert": record.model_dump(),
            "dispatch": dispatch,
        }

    @application.get("/api/export/csv")
    async def export_csv(
        request: Request,
        priority: str | None = Query(default=None),
        q: str | None = Query(default=None),
    ) -> Response:
        store = _get_store(request)
        leads = store.list_leads(priority=priority, query=q)
        csv_text = export_leads_csv(leads)
        return Response(
            content=csv_text,
            media_type="text/csv; charset=utf-8",
            headers={
                "Content-Disposition": 'attachment; filename="leadpulse-leads.csv"',
            },
        )

    return application


app = create_app()
