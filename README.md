# DataPilot

Multi-agent copilot for a data platform: SQL Analyst, Knowledge (RAG) and Ops Triage agents
under a LangGraph supervisor, with tools exposed over MCP. Built locally, then deployed to AWS.

## Quick start (Windows 11)
    copy .env.example .env        # add your API key(s)
    docker compose up -d
    uv sync
    uv run python scripts/smoke_test.py

## Layout
    src/datapilot/agents      supervisor + specialist agents (Phases 2-5)
    src/datapilot/rag         ingestion, chunking, retrieval (Phase 2)
    src/datapilot/sql         schema RAG, SQL guardrails (Phase 3)
    src/datapilot/mcp_server  MCP tool server (Phase 4)
    src/datapilot/api, ui     FastAPI + Chainlit (Phase 6)
    data/                     synthetic data, runbooks, logs (Phase 1)
    evals/                    golden sets + scoring (Phase 7)
    infra/db, infra/aws       local DB init, AWS CDK (Phase 8)
