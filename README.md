# SprintPulse

A local React application for investigating sprint blockers and reviewing evidence-backed status reports. Three specialist agents use Nebius through LangChain; a deterministic LangGraph coordinator controls execution and approval. Mem0 supplies contextual recall, and SQLite stores exact history and durable workflow checkpoints.

## Start on your Mac

Requirements: Python 3.11 or newer, Node.js 20.9 or newer, and npm. Copy `backend/.env.example` to `backend/.env` and set `MEM0_API_KEY`, `NEBIUS_API_KEY`, and `NEBIUS_MODEL`. Your populated file stays local and is ignored by Git.

```bash
cd sprintpulse
./Start-SprintPulse.command
```

On first launch the script creates an isolated Python environment and installs dependencies. It installs the frontend dependencies if missing, then starts both services. Open **http://localhost:3000**. Keep the terminal open; Control-C stops both services. The launcher does not stop unrelated applications using ports 3000 or 8000.

1. Click **Load sample project**. The fictional dataset has 25 tasks across three dated sprints, 10 notes, 5 pull requests, 3 deployments, and 3 incidents.
2. Open **Project data** and click **Sync to Mem0**. This sends only the selected project's contextual records to your hosted Mem0 account. Submitted writes may not be immediately searchable; original source IDs must survive retrieval before context is used as evidence.
3. Open **Ask SprintPulse** and ask which blockers carried over from earlier sprints. Follow-up questions can use the prior completed answer within the same project and snapshot.
4. Generate a report, inspect its sources, edit or request a revision, and approve it. Download the approved Markdown from **Reports**.
5. To demonstrate restart recovery, stop the app while a report awaits review, restart it, and reopen that report from its history.

All sample content is visibly synthetic. Live agent responses are not mocked. If the provider is unavailable, the dashboard and exact analysis remain available while the agent run reports a failure. Tests use explicit fake model adapters; those adapters are never selected by application configuration.

## Configuration

`backend/.env` contains `MEM0_API_KEY`, `NEBIUS_API_KEY`, `NEBIUS_MODEL`, `DATA_DIR`, and `FRONTEND_ORIGIN`. Keys are never sent to the frontend or printed by the connection checker. Provider URLs are fixed to the official Nebius Token Factory and Mem0 endpoints.

The frontend defaults to `http://127.0.0.1:8000/api/v1`. To override it, create `frontend/.env.local` from `.env.example`. Only the public API URL belongs in that file.

```bash
python3 backend/scripts/check_connections.py
```

This separately verifies a Nebius tool-call round trip and a scoped Mem0 read. It does not validate memory writes or application-specific provenance.

## Run services separately

```bash
# Terminal 1, from sprintpulse/backend
.venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8000

# Terminal 2, from sprintpulse/frontend
npm run dev -- --webpack
```

API documentation: http://127.0.0.1:8000/docs. The backend must run with one process; its local work queues and SQLite checkpoint adapter are not designed for multiple server workers.

## Verification

```bash
# From sprintpulse/backend
.venv/bin/python -m pytest -q

# From sprintpulse/frontend
npm run typecheck
npm run build -- --webpack
```

Tests cover deterministic history, duplicate imports, conflicting snapshots, scope isolation, dependency cycles, CSV validation, specialist routing, unavailable memory, citation rejection, durable review after restart, revisions, stale/duplicate approval, SSE activity, and approved export.

Automated tests use simulated model adapters. Complete a live-provider and browser walkthrough before relying on the application for a demonstration or pilot.

## Data and operational boundaries

- `backend/data/` stores the local databases and is excluded from Git. Do not remove it if you want to retain reports and checkpoints.
- A sample reload is idempotent. Reading or asking questions never creates extra historical sprint observations.
- CSV uploads are previewed and validated before commit. Create a separate project to import your own data; the provided CSV is a synthetic example.
- Mem0 writes have a local sync ledger. A timeout after possible remote acceptance is marked uncertain and is not automatically retried. Inspect those records in the Mem0 dashboard before any manual remediation.
- Human approval authorizes only the local final report. The app never posts to Slack, edits tickets, merges code, or deploys anything.
- This is a local single-user MVP. Public hosting requires authentication, stronger tenant authorization, upload retention controls, and provider account review.

## Attribution

Inspired by The Gen Academy Week 3 Intelligent Project Status Agent use case and its LangChain, LangGraph, and Mem0 solution kit. This repository contains the SprintPulse application. The supplied academy handout and solution kits are not redistributed.

Project documentation is maintained locally and excluded from this repository.
