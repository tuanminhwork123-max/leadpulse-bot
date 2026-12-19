# LeadPulse Automator

**Async Multi-Source Opportunity & Lead Scraper, Hybrid Relevance Scorer, SQLite Deduplication Pipeline, Formula-Safe CSV Exporter, and Telegram/Webhook Alert Bot** — bundled with a sleek FastAPI **Dark Ops Growth Intelligence Terminal**.

![LeadPulse Automator Dashboard](docs/screenshots/dashboard.png)

---

## Key Capabilities

- **Async Multi-Source Ingestion (`httpx` + `BeautifulSoup4` + `ElementTree`):** Concurrently collects opportunities from RSS/Atom XML feeds, HTML job/contract boards (`<article class="listing">`), and JSON RFP endpoints while gracefully skipping malformed or unreachable sources.
- **Hybrid Deterministic + Optional Gemini AI Scorer:** Computes transparent `0–100` relevance scores using weighted target keywords (title hits outweigh summary hits), B2B budget/automation intent bonuses, and negative keyword penalties (`unpaid`, `wordpress`, etc.), plus tailored 1-sentence outreach pitch angles. Supports optional `gemini-2.5-flash` enrichment with safe fallback when no API key is configured.
- **Bulletproof SQLite Deduplication (`SHA-256` URL Hashing):** Canonicalizes URLs (stripping `utm_*` / `ref` tracking parameters and trailing slashes) and enforces `UNIQUE` `url_hash` constraints so consecutive scans never duplicate records or spam duplicate alerts.
- **Telegram Bot & Generic Webhook Dispatcher:** Sends formatted HTML alert cards via Telegram `sendMessage` or custom webhook URLs. Automatically degrades to **Dry-Run Preview Mode** when credentials are unset and handles HTTP `401`/`500` or network errors without crashing the pipeline.
- **Formula-Safe CSV / Google Sheets Export:** Neutralizes spreadsheet formula injection (`=`, `+`, `-`, `@`, `\t`, `\r`) with RFC-4180 compliant quoting so exported leads are safe to open in Excel or import into Google Sheets.
- **Live Editable Scoring Rules:** Update target keywords, negative keywords, and minimum alert thresholds in the UI (`PUT /api/profile`) to immediately rescore the entire SQLite pipeline in place.

---

## System Architecture

```mermaid
flowchart LR
    subgraph Sources["Multi-Source Feeds"]
        RSS["RSS / Atom XML"]
        HTML["HTML Contract Board"]
        JSON["JSON RFP Feed"]
    end

    subgraph Engine["Async Python Pipeline (FastAPI)"]
        Scraper["app/scraper.py<br/>httpx.AsyncClient + BS4 + ET"]
        Scorer["app/scorer.py<br/>Deterministic + Optional Gemini"]
        Store["app/storage.py<br/>SQLite + SHA-256 url_hash Dedup"]
        Notifier["app/notifier.py<br/>Telegram / Webhook / Safe CSV"]
    end

    subgraph Outputs["Delivery & Ops UI"]
        UI["Dark Ops Terminal<br/>HTML / CSS / Vanilla JS"]
        TG["Telegram Bot / Webhook<br/>Live or Dry-Run Preview"]
        CSV["Formula-Safe CSV<br/>Excel & Google Sheets"]
    end

    RSS --> Scraper
    HTML --> Scraper
    JSON --> Scraper
    Scraper --> Scorer
    Scorer --> Store
    Store --> Notifier
    Store --> UI
    Notifier --> TG
    Notifier --> CSV
```

---

## Project Structure

```text
02-leadpulse-bot/
├── app/
│   ├── fixtures/
│   │   ├── remote_ai_rss.xml          # 5 realistic RSS items
│   │   ├── b2b_automation_board.html  # 4 HTML contract cards
│   │   └── startup_rfp_feed.json      # 4 JSON RFP objects
│   ├── static/
│   │   ├── index.html                 # Dark Ops Growth Intelligence Terminal
│   │   ├── style.css                  # High-contrast slate/cyan/emerald UI
│   │   └── app.js                     # Live filters, Telegram preview, profile editor
│   ├── main.py                        # FastAPI factory, lifespan auto-seed, REST routes
│   ├── models.py                      # Pydantic schemas
│   ├── scraper.py                     # Concurrent RSS/HTML/JSON parsers & fetcher
│   ├── scorer.py                      # Weighted deterministic scorer + Gemini helper
│   ├── storage.py                     # SQLite store with SHA-256 URL-hash dedup
│   └── notifier.py                    # Telegram Bot, Webhook, formula-safe CSV export
├── docs/screenshots/dashboard.png     # Headless Chrome visual verification
├── scripts/capture_screenshot.py      # Reproducible UI screenshot generator
├── tests/test_leadpulse.py            # 18 pytest tests (respx mocks + tmp_path DB)
├── Dockerfile
├── render.yaml
├── requirements.txt
└── .env.example
```

---

## Quickstart (Local)

```bash
# 1. Install dependencies
pip install -r requirements.txt

# 2. (Optional) Configure Telegram / Webhook / Gemini credentials
cp .env.example .env

# 3. Start the FastAPI server (loads .env if present; auto-seeds fixtures in dry-run preview mode when DB is empty)
uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

Open **http://127.0.0.1:8000** in your browser. Interactive OpenAPI docs are available at **http://127.0.0.1:8000/docs**.

### Run Tests

```bash
pytest tests -v
```

---

## API Reference

| Method | Endpoint | Description |
| :--- | :--- | :--- |
| `GET` | `/` | Serves the Dark Ops Growth Intelligence Terminal dashboard |
| `GET` | `/api/health` | Health check with pipeline statistics (`total_leads`, `duplicates_filtered`, `alerts_count`) |
| `GET` | `/api/leads` | List scored leads; supports `?priority=HIGH|MEDIUM|LOW` and `?q=<keyword>` |
| `POST` | `/api/scan` | Trigger multi-source scan (`include_fixtures`, `custom_rss_urls`, `use_llm`); returns `ScanResult` |
| `GET` | `/api/profile` | Retrieve active `ScoringProfile` (target keywords, negative keywords, min alert score) |
| `PUT` | `/api/profile` | Save updated `ScoringProfile` and immediately rescore all stored leads |
| `GET` | `/api/alerts` | List recent Telegram/Webhook alert records and dry-run payload previews |
| `POST` | `/api/notify/test` | Dispatch a test alert (live or dry-run preview) for a specific `lead_id` or top lead |
| `GET` | `/api/export/csv` | Download RFC-4180 formula-safe CSV of leads (respects optional `priority` & `q` filters) |

---

## Environment Variables

| Variable | Required | Behavior when unset |
| :--- | :---: | :--- |
| `GEMINI_API_KEY` | Optional | Uses fast deterministic scoring only |
| `TELEGRAM_BOT_TOKEN` | Optional | Falls back to `WEBHOOK_URL` or `dry_run_preview` mode |
| `TELEGRAM_CHAT_ID` | Optional | Required alongside `TELEGRAM_BOT_TOKEN` for live Telegram delivery |
| `WEBHOOK_URL` | Optional | Receives JSON payloads if Telegram credentials are not set |
| `LEADPULSE_DB_PATH` | Optional | Defaults to `data/leads.db` |
| `LEADPULSE_AUTO_SEED` | Optional | Defaults to `1` (auto-scans fixtures when DB is empty on startup) |

---

## Deploy to Render

This repository ships with a production `Dockerfile` and `render.yaml` Blueprint:

1. Push the repository to GitHub/GitLab.
2. In Render, click **New + -> Blueprint** and connect the repository.
3. Render reads `render.yaml`, builds the Python 3.12 container, runs `/api/health` checks, and exposes the FastAPI dashboard on HTTPS.
4. Add optional `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `WEBHOOK_URL`, or `GEMINI_API_KEY` secrets in the Render dashboard environment settings.
