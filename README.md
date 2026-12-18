# StockPulse — Multi-Agent ADK Stock Tracker, Portfolio Analyzer & Comparison Dashboard

**StockPulse** is a synthetic, public multi-agent AI application built with **Google Agent Development Kit (ADK-Python)** and **Gemini 4** models. It tracks US stock prices, imports uploaded CSV/JSON portfolios with PII scrubbing and Human-in-the-Loop (HITL) approval, delivers scheduled pre-market (8:30 AM ET) and post-close (4:15 PM ET) summaries, compares multi-stock performance on an interactive dashboard, and lets users chat directly against their portfolio and market data.

> **Disclaimer:** StockPulse is an educational and synthetic demo project. All portfolio-fit outputs are for informational purposes only and do not constitute financial, investment, or tax advice.

## Architecture

* **Root Coordinator (`portfolio_coordinator`, `gemini-4-hydrogen`)**: Routes requests to specialist sub-agents and resolves HITL confirmations.
* **Market Data Specialist (`market_data_agent`, `gemini-4-hydrogen`)**: Live quotes (`yfinance`), historical trends, multi-stock normalized comparisons, and news (`yfinance` + Google News RSS fallback).
* **Portfolio Manager (`portfolio_manager_agent`, `gemini-4-hydrogen`)**: Persistent holdings & risk profile CRUD, CSV/JSON investment upload parser (with PII column stripping), and HITL approval gates.
* **Portfolio Fit Analyst (`portfolio_advisor_agent`, `gemini-4-carbon`)**: Evaluates concentration risk, volatility alignment, momentum, and news sentiment against user risk profiles.
* **Daily Digest Pipeline (`daily_digest_pipeline`, ADK `SequentialAgent`)**: `digest_data_collector` (`gemini-4-hydrogen`) -> `digest_synthesizer` (`gemini-4-carbon`) -> `digest_dispatcher` (`gemini-4-hydrogen`) triggered by Cloud Scheduler or local CLI.
* **Interactive Dashboard (`GET /dashboard`)**: Portfolio KPIs, sector allocation donut chart, normalized multi-stock return comparison chart, CSV/JSON upload with HITL buttons, FinOps spend badge, and context-aware **Chat With Your Data**.

## Externalized Configuration (Zero Hardcoding)

All non-secret settings live in Pydantic-validated YAML files under `config/`:
* `config/app.yaml`: Runtime mode, market schedules, SQLite/Firestore storage, compaction limits, SMTP/webhook settings, and OpenTelemetry config.
* `config/models.yaml`: 3-tier Gemini 4 routing (`gemini-4-hydrogen`, `gemini-4-neon`, `gemini-4-carbon`), generation parameters, and per-1M token FinOps rates.
* `config/guardrails.yaml`: Compliance disclaimers, blocked input/output patterns, HITL-gated tools, PII redaction regex/DLP infoTypes, risk-profile caps, and FinOps daily/monthly budgets.
* `config/prompts.yaml`: Shared system constitution and specialist agent instructions.

## AgentOps 95-Point Rubric Coverage

| Category | Criteria Covered | Code Evidence |
| :--- | :--- | :--- |
| **1. Tool & Interface Design (20)** | Docstrings, Descriptive Naming, Explicit JSON Schemas, Guided Error Handling | `stock_pulse/schemas/models.py`, `stock_pulse/tools/*.py` |
| **2. Context & Memory (20)** | System Constitution, History Compaction, Persistent State, Async Memory | `config/prompts.yaml`, `stock_pulse/memory/*.py`, `stock_pulse/storage/repository.py` |
| **3. Orchestration & Logic (20)** | Multi-Agent Coordinator + SequentialAgent, Gemini 4 Routing, Guardrails/Self-Eval, HITL Hooks | `stock_pulse/agents/*.py`, `stock_pulse/config/model_router.py`, `stock_pulse/plugins/*.py` |
| **4. Observability & Tracing (20)** | Structured JSON Logging, Intent vs. Outcome Capture, OpenTelemetry Tracing, PII Redaction (Cloud DLP + Regex) | `stock_pulse/observability/*.py`, `stock_pulse/plugins/guardrails.py` |
| **5. Infrastructure & CI/CD (15)** | Automated Golden-Dataset Evals, Terraform IaC + ADK CLI, Secret Manager Injection | `evals/`, `tests/`, `.github/workflows/ci.yml`, `infra/terraform/`, `stock_pulse/config/secrets.py` |

## Quick Start (Local Development)

```bash
# 1. Create virtual environment and install dependencies
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"

# 2. Configure local environment (never commit .env)
cp .env.example .env

# 3. Run unit tests and golden-dataset evaluation suite (deterministic mock mode)
MARKET_DATA_MODE=mock pytest -v
MARKET_DATA_MODE=mock python3 evals/run_evals.py

# 4. Launch the FastAPI server + Interactive Dashboard
uvicorn stock_pulse.server:app --host 0.0.0.0 --port 8080 --reload
# Open http://localhost:8080/dashboard

# 5. Or launch the native ADK Web UI
adk web .

# 6. Run a local pre-market or post-close digest dry-run
MARKET_DATA_MODE=mock python3 -m stock_pulse.server --run-digest pre_market
```

## Deploying to Google Cloud (Terraform IaC)

```bash
cd infra/terraform
terraform init
terraform plan \
  -var="project_id=YOUR_GCP_PROJECT" \
  -var="container_image=us-central1-docker.pkg.dev/YOUR_GCP_PROJECT/stock-pulse/stock-pulse:latest"
terraform apply
```

Terraform provisions Cloud Run v2, Firestore Native, Secret Manager secrets, Cloud Scheduler weekday jobs (`8:30 AM ET` pre-market and `4:15 PM ET` post-close), least-privilege IAM service accounts, and enables Cloud DLP and Cloud Trace APIs.
