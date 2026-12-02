# Finora AI — Autonomous Multi-Agent CA Firm System

<div align="center">

![Finora AI](https://img.shields.io/badge/Finora%20AI-CA%20Firm%20Platform-4f46e5?style=for-the-badge&logo=probot)
![Python](https://img.shields.io/badge/Python-3.12-3776ab?style=for-the-badge&logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-0.115+-009688?style=for-the-badge&logo=fastapi&logoColor=white)
![LangGraph](https://img.shields.io/badge/LangGraph-Multi--Agent-orange?style=for-the-badge)
![React](https://img.shields.io/badge/React-18.3-61dafb?style=for-the-badge&logo=react&logoColor=black)
![TypeScript](https://img.shields.io/badge/TypeScript-5.6-3178c6?style=for-the-badge&logo=typescript&logoColor=white)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-16-336791?style=for-the-badge&logo=postgresql&logoColor=white)
![Docker](https://img.shields.io/badge/Docker-Compose-2496ed?style=for-the-badge&logo=docker&logoColor=white)

**An AI-assisted Chartered Accountancy & Pakistan Tax Advisory platform designed for CA firms to import, structure, review, reconcile, compute, and report on client financial records.**

[Overview](#-overview--intended-users) • [Architecture](#-system-modules--architecture) • [Tech Stack](#-technology-stack--versions) • [Configuration](#-environment-variables--configuration) • [Setup](#-installation--setup) • [Running & Tests](#-running-the-application--tests) • [Status & Limitations](#-implementation-status--known-limitations)

</div>

---

## 📌 Overview & Intended Users

**Finora AI** is a multi-tenant Chartered Accountancy and Tax Compliance platform built around a **modular multi-agent architecture**. In a traditional CA practice, clients maintain their own bookkeeping and provide raw source files (Trial Balances, General Ledgers, bank statements, invoices, and withholding tax certificates). Finora automates document intake, OCR table extraction, cross-document reconciliation, period-end adjustments, statutory Pakistan tax computations, and FBR IRIS filing packs—while keeping Chartered Accountants in control through **Human-in-the-Loop (HITL) approval gates**.

### Intended Users
- **Chartered Accountants & CA Reviewers**: Review flagged anomalies, approve period-end adjustments, sign off on financial statements, and authorize tax filings.
- **Accountants & Tax Associates**: Upload client source files, run accounting/taxation pipelines, map accounts, and prepare workpapers.
- **Firm Administrators**: Bootstrap firm workspaces, manage users/RBAC roles, and configure approved AI model routing.
- **Client Users**: Scoped access to their organization's engagements and submitted records.

> **Core Architectural Boundary**: Finora reviews, reconciles, and reports on client source records. It does **not** replace a client's general ledger or bookkeeping system. Uploaded source files remain immutable in object storage, and all authoritative financial/tax arithmetic uses pure Python `Decimal` services rather than LLM estimation.

---

## 🏛 System Modules & Architecture

Finora implements a **Hybrid State Architecture**: a **Central Shared Data Layer** paired with **independent module state graphs** for Accounting, Pakistan Taxation, and Cross-Module Orchestration.

```mermaid
flowchart TD
    subgraph ClientSource ["Client Source Data"]
        F1["Invoices & Receipts (PDF / Images)"]
        F2["Trial Balance & GL (Excel / CSV)"]
        F3["Bank Statements & CPRs"]
    end

    subgraph CentralLayer ["Central Shared Data Layer (Versioned & Immutable)"]
        SD["Shared Document Ingestion & MinIO Storage"]
        AM["ApprovedModuleOutput (v1, v2...)"]
        DEP["Cross-Module Invalidation & Lineage Tracking"]
    end

    subgraph Module1 ["1. Accounting Module (LangGraph)"]
        A1["Agent 1: Intake & OCR"] --> A2["Agent 2: Review & Recon"]
        A2 --> A3["Agent 3: Period Adjustments"]
        A3 --> GATE1{"CA Gate 1: Approval"}
        GATE1 -->|Approved| A4["Agent 4: Reporting & Tie-Out"]
        A4 -->|Auto-Publish| AM
    end

    subgraph Module2 ["2. Taxation Module (LangGraph - Pakistan Tax)"]
        T1["Agent 1: Tax Intake & Profile"] --> T2["Agent 2: Data & WHT Recon"]
        T2 --> T3["Agent 3: Deterministic Tax Engine"]
        T3 --> GATE2{"CA Gate 2: Approval"}
        GATE2 -->|Approved| T4["Agent 4: IRIS Form IT-1 Pack"]
    end

    subgraph Orchestrator ["Complete CA Workflow Orchestrator"]
        ORCH["Cross-Module Validation Tie-Out (PBT Match)"]
        FINAL{"Final CA Sign-Off"}
    end

    ClientSource --> SD
    SD --> Module1
    AM -->|Mode A: Published Accounting| T2
    ClientSource -.->|Mode B: Direct Upload| T2
    AM --> ORCH
    T4 --> ORCH
    ORCH --> FINAL
```

### Main System Modules

1. **Central Shared Data Layer & Identity/RBAC (`backend/app/services/`, `backend/app/models/`)**
   - Multi-tenant firm and client isolation, JWT authentication (`HS256`) with refresh cookies, Argon2 password hashing, and cryptographic audit logging.
   - Immutable document storage in MinIO with transactional outbox events published to Kafka.
   - Versioned `ApprovedModuleOutput` registry with dependency invalidation: when an accounting run is updated (e.g., `v1 → v2`), dependent taxation runs are automatically flagged `is_outdated=True`.

2. **Accounting Module — 4 Agents orchestrated by a LangGraph workflow (`backend/app/agents/`, `backend/app/workflows/accounting/`; see `ca-firm-system/docs/workflows.md`)**
   - **Agent 1 (`intake_agent`)**: Parses Excel (`.xlsx`, `.xls`), CSV, digital PDFs, and scanned PDFs/images (via `ocrmypdf` / Tesseract OCR), classifying columns, normalizing dates/amounts, and flagging data-quality anomalies.
   - **Agent 2 (`accounting_review_agent`)**: Reconciles sales, purchases, cash/bank records, inventory, and payroll; detects duplicates, discrepancies, and missing supporting records.
   - **Agent 3 (`adjustments_agent`)**: Computes accruals, prepayments, and depreciation schedules (Straight Line / Reducing Balance) and proposes adjusting journal entries.
   - **Agent 4 (`reporting_agent`)**: Produces the Adjusted Trial Balance, Balance Sheet, and Profit & Loss Statement with balance-sheet tie-out validation after CA Gate 1 approval.

3. **Pakistan Taxation Module (partially implemented) — 4 Agents orchestrated by a LangGraph workflow (`backend/app/agents/tax_*`, `backend/app/taxation/`)**
   - **Agent 1 (`tax_intake_agent`)**: Captures taxpayer legal form, NTN, STRN, residential status, and obligations under the Income Tax Ordinance 2001, Sales Tax Act 1990, and provincial authorities (PRA, SRB, KPRA, BRA, ICT).
   - **Agent 2 (`tax_data_agent`)**: Supports **Mode A (Integrated)** using published Accounting outputs or **Mode B (Standalone)** using raw client files; maps Trial Balance accounts to FBR categories and reconciles WHT certificates (CPRs).
   - **Agent 3 (`tax_computation_agent`)**: Deterministic `Decimal` Book-to-Tax bridge (`Taxable Income = PBT + Inadmissible Expenses (s.21) - Admissible Deductions (s.22)`) comparing Normal CIT, Minimum Tax (s.113), Alternate Corporate Tax (s.113C), and Super Tax (s.4C) slabs.
   - **Agent 4 (`tax_review_agent`)**: Validates cross-checks, maps figures to FBR IRIS Form IT-1 return codes (`7001–7017`), manages CA Gate 2 approval, and records filing evidence.

4. **Complete CA Workflow Orchestrator & Background Workers (`backend/app/workflows/`, `workers/`)**
   - Coordinates the end-to-end 8-step Accounting → Taxation pipeline with cross-module PBT tie-out checks.
   - `ca-firm-workers` consumes Kafka event envelopes asynchronously and exposes a health endpoint on port `8001`.

5. **Frontend Web Application (`frontend/`)**
   - React + TypeScript + Material UI v6 workspace featuring module-specific views for Accounting, Taxation, Complete CA Workflow orchestration, Shared Data lineage, AI Model Routing, and Audit Logs.

---

## 🛠 Technology Stack & Versions

| Layer | Technology | Version / Requirement |
|---|---|---|
| **Backend Runtime** | Python | `3.12` (container) / `>=3.11` required |
| **Backend Framework** | FastAPI, Pydantic, Uvicorn | `>=0.115`, Pydantic `>=2.8`, Uvicorn `>=0.30` |
| **Agent Orchestration** | LangGraph (LLM calls go through the LiteLLM proxy over HTTP) | `langgraph >=0.2,<1.0` |
| **ORM & Migrations** | SQLAlchemy (Async), asyncpg, Alembic | `sqlalchemy[asyncio] >=2.0`, `alembic >=1.13` |
| **Document & OCR** | PyMuPDF, openpyxl, xlrd, ocrmypdf, Tesseract OCR | `pymupdf >=1.24`, `ocrmypdf >=16.0`, `tesseract-ocr` |
| **Frontend** | React, TypeScript, Material UI, Vite | React `18.3.x`, TS `~5.6.2`, MUI `6.1.x`, Vite `5.4.x` |
| **Node.js** | Node.js | `22` (Docker) / `20+` (local host) |
| **Database** | PostgreSQL | `16-alpine` |
| **Cache & Locks** | Redis | `7-alpine` |
| **Message Broker** | Apache Kafka (KRaft mode) | `3.8.1` |
| **Object Storage** | MinIO (S3-compatible) | `pgsty/minio:latest` |
| **LLM Gateway** | LiteLLM Proxy | `ghcr.io/berriai/litellm:main-stable` |
| **Reverse Proxy** | Nginx | `1.27-alpine` |
| **Containers** | Docker & Docker Compose | Compose v2+ |

---

## 🔐 Environment Variables & Configuration

All runtime configuration lives in `ca-firm-system/.env` (created from `ca-firm-system/.env.example`). **Never commit `.env`, passwords, or API keys to version control.**

### Creating Your `.env` File
```bash
cd ca-firm-system
cp .env.example .env
```

### Required Variables to Customize (`CHANGE_ME`)
| Variable | Purpose | Notes |
|---|---|---|
| `POSTGRES_USER`, `POSTGRES_DB`, `POSTGRES_PASSWORD` | PostgreSQL credentials | Use URL-safe characters (`letters/digits/-_.~`) |
| `REDIS_PASSWORD` | Redis auth password | Used in `REDIS_URL` |
| `MINIO_ROOT_USER`, `MINIO_ROOT_PASSWORD` | MinIO S3 admin credentials | Password must be at least 8 characters |
| `MINIO_BUCKET` | Default object storage bucket | Defaults to `ca-firm-files` |
| `LITELLM_MASTER_KEY` | Auth key between backend & LiteLLM | Must start with `sk-` (e.g., `sk-<random>`) |
| `JWT_SECRET` | Signs HS256 access tokens | **Must be ≥ 32 chars** (generate via `openssl rand -hex 32`) |
| `COOKIE_SECURE` | Refresh cookie `Secure` flag | `false` for `http://localhost`; **must be `true`** behind TLS in staging/prod |
| `CORS_ALLOWED_ORIGINS` | Allowed browser origins | Defaults to `http://localhost:8080` |

### Optional LLM Provider Keys (LiteLLM Container Only)
Provider keys are read **only by the `litellm` proxy container** (configured in `ca-firm-system/infrastructure/litellm/config.yaml`) and are never exposed to the frontend:
- `OPENAI_API_KEY` (`fast-general`, `strong-general`)
- `ANTHROPIC_API_KEY` (`claude-balanced`)
- `GEMINI_API_KEY` (`gemini-fast`)
- `GROQ_API_KEY` / `CENT_AI_KEY` (`gpt-6-luna`)

> Leave provider keys blank if you only want to run deterministic accounting/tax workflows without LLM assistance.

### Default Host Port Bindings (Bound to `127.0.0.1`)
- `NGINX_HOST_PORT=8080` (Main web app)
- `FRONTEND_HOST_PORT=5173` (Vite dev server)
- `BACKEND_HOST_PORT=8000` (FastAPI)
- `WORKER_HEALTH_HOST_PORT=8001` (Kafka worker health)
- `POSTGRES_HOST_PORT=5432`
- `REDIS_HOST_PORT=6379`
- `KAFKA_EXTERNAL_PORT=29092`
- `MINIO_API_HOST_PORT=9000` / `MINIO_CONSOLE_HOST_PORT=9001`
- `LITELLM_HOST_PORT=4000`

---

## 🚀 Installation & Setup

### Option A: Full Stack with Docker Compose (Recommended)

1. **Clone the repository and configure `.env`:**
   ```bash
   git clone https://github.com/hussnainali17/finora-ai.git
   cd finora-ai/ca-firm-system
   cp .env.example .env
   # Edit .env and replace all CHANGE_ME values
   ```

2. **Build and start all services:**
   ```bash
   docker compose up --build
   ```
   *(Or run detached via `make up`.)*
   This automatically starts `postgres`, `redis`, `kafka`, `minio`, runs `minio-init` (creates the bucket with versioning), runs `migrate` (`alembic upgrade head`), and launches `litellm`, `backend`, `worker`, `frontend`, and `nginx`.

3. **Bootstrap your first CA firm and admin account** *(there is no public sign-up endpoint)*:
   ```bash
   docker compose exec -e BOOTSTRAP_ADMIN_PASSWORD="YourStrongPassword123!" backend \
     python -m app.cli bootstrap-firm \
     --firm-name "Finora Advisory Services" \
     --slug finora \
     --admin-email admin@finora.example \
     --admin-name "Principal CA"
   ```

4. **Access the services:**
   | Service | URL |
   |---|---|
   | **Finora Web App (Nginx)** | `http://localhost:8080` |
   | **Vite Dev Server (Direct)** | `http://localhost:5173` |
   | **FastAPI Swagger Docs** | `http://localhost:8000/docs` |
   | **MinIO Console** | `http://localhost:9001` |
   | **LiteLLM Gateway** | `http://localhost:4000` |
   | **Worker Health** | `http://localhost:8001/health/live` |

---

### Option B: Local Host Development (Without Dockerizing App Code)

If you prefer running the Python backend, workers, and React frontend directly on your host while keeping supporting infrastructure in Docker:

1. **Start supporting services in Docker:**
   ```bash
   cd ca-firm-system
   docker compose up -d postgres redis kafka minio minio-init litellm
   ```

2. **Install system OCR dependency (for scanned PDFs/images):**
   - **Ubuntu/Debian**: `sudo apt-get install -y tesseract-ocr`
   - **macOS**: `brew install tesseract`
   - **Windows**: Install Tesseract OCR and ensure `tesseract.exe` is on your `PATH`.

3. **Backend setup & database migration:**
   ```bash
   cd ca-firm-system/backend
   python -m venv .venv
   # Activate venv (Linux/macOS: source .venv/bin/activate | Windows PowerShell: .venv\Scripts\Activate.ps1)
   pip install -e ".[dev]"

   # Export DATABASE_URL, REDIS_URL, MINIO_*, LITELLM_*, JWT_SECRET matching your .env
   alembic upgrade head
   ```

4. **Workers setup:**
   ```bash
   cd ca-firm-system/workers
   python -m venv .venv
   # Activate venv
   pip install -e ".[dev]"
   ```

5. **Frontend setup:**
   ```bash
   cd ca-firm-system/frontend
   npm ci
   ```

---

## 🧪 Running the Application & Tests

### Running Locally (Option B)
- **Backend API:**
  ```bash
  cd ca-firm-system/backend
  uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
  ```
- **Background Kafka Worker:**
  ```bash
  cd ca-firm-system/workers
  python -m ca_workers.main
  ```
- **Frontend Dev Server:**
  ```bash
  cd ca-firm-system/frontend
  npm run dev
  ```

### Running Tests & Quality Checks

From `ca-firm-system/` (with `Makefile` shortcuts):
```bash
make test    # Runs backend pytest, workers pytest, and frontend vitest
make lint    # Runs ruff, mypy, eslint, tsc, and prettier checks
make check   # Runs both lint and test
```

Or run each suite individually:
- **Backend (Pytest):**
  ```bash
  cd ca-firm-system/backend
  # Optional: set TEST_DATABASE_URL to a disposable PostgreSQL DB for DB-backed integration tests
  python -m pytest -v
  ```
- **Workers (Pytest):**
  ```bash
  cd ca-firm-system/workers
  python -m pytest -v
  ```
- **Frontend (Vitest, TypeScript, ESLint):**
  ```bash
  cd ca-firm-system/frontend
  npm test
  npm run typecheck
  npm run lint
  ```

---

## ⚠ Implementation Status & Known Limitations

- **Implemented Core**: Multi-tenant authentication & RBAC, immutable MinIO storage with Kafka outbox, Accounting Module (4 LangGraph agents + CA Gate 1 + deterministic reporting), Pakistan Taxation Module (4 LangGraph agents + deterministic Book-to-Tax, s.113, s.113C, and s.4C engine + IRIS Form IT-1 pack + CA Gate 2), Central Shared Data Layer with versioned `ApprovedModuleOutput` and staleness invalidation, Complete CA Workflow Orchestrator, and the React/MUI frontend.
- **Audit Module (Future Work)**: `AuditModuleState` and shared data contracts are pre-wired in the backend, but Audit agents and UI workflows are not yet implemented.
- **In-Process File Parsing**: Spreadsheet, PDF, and OCR extraction currently execute in-process inside the backend container; sandboxed worker isolation for untrusted uploads is planned as a production-hardening step.
- **Local vs. Production Hardening**: The default `.env.example` and Docker Compose setup target local development (`APP_ENV=local`, `COOKIE_SECURE=false`, `pgsty/minio:latest`). Production deployments require TLS termination, `COOKIE_SECURE=true`, strong rotated secrets, and pinned container image tags.
- **LLM & OCR Dependencies**: AI-assisted column classification and review suggestions require at least one valid provider API key in `litellm` and firm-level model selection in the UI (deterministic calculations work without LLM keys). Scanned PDF/image extraction requires `tesseract-ocr`.

---

## 📂 Repository Structure

```text
Finora/
├── README.md                                  # Project overview & setup guide (this file)
├── CA_Firm_System_Development_README.md       # Detailed build specification & roadmap
├── sample_general_ledger_run/                 # Sample client datasets for testing
└── ca-firm-system/
    ├── .env.example                           # Environment variable template
    ├── docker-compose.yml                     # Full local stack orchestration
    ├── Makefile                               # Setup, run, lint, and test shortcuts
    ├── backend/
    │   ├── pyproject.toml                     # Python dependencies, ruff, mypy, pytest config
    │   ├── migrations/versions/               # Alembic migrations (0001 - 0013)
    │   ├── app/
    │   │   ├── agents/                        # 4 Accounting + 4 Taxation LangGraph agents
    │   │   ├── api/                           # FastAPI REST endpoints
    │   │   ├── models/                        # SQLAlchemy ORM models
    │   │   ├── schemas/                       # Pydantic v2 schemas
    │   │   ├── services/                      # Shared data layer, domain & tax services
    │   │   ├── taxation/rules/                # Versioned Pakistan tax rate cards
    │   │   └── workflows/                     # LangGraph orchestrators & module states
    │   └── tests/                             # Pytest unit & integration suites
    ├── frontend/
    │   ├── package.json                       # React 18, TypeScript, MUI v6, Vite, Vitest
    │   └── src/
    │       ├── app/                           # Routing & theme
    │       ├── components/navigation/         # Sidebar & header
    │       ├── features/                      # Accounting, taxation, orchestration, admin UI
    │       ├── services/                      # API client services
    │       └── types/                         # TypeScript definitions
    ├── infrastructure/                        # LiteLLM, Nginx, and Kafka configs
    └── workers/                               # Asynchronous Kafka event consumers
```

---

## 📄 License & Credits

Developed as a Final Year Project for Chartered Accountancy & Tax Automation.  
Built by [Hussnain Ali](https://github.com/hussnainali17).
