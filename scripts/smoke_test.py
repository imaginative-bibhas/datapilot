"""Phase 0 smoke test: verifies LLM access and the local Postgres + pgvector container.

Run:  uv run python scripts/smoke_test.py
"""
import os
import sys

from dotenv import load_dotenv

load_dotenv()
PROMPT = [{"role": "user", "content": "Reply with exactly: DataPilot online"}]


def check_llm(model: str) -> bool:
    from litellm import completion

    try:
        resp = completion(model=model, messages=PROMPT)
        text = (resp.choices[0].message.content or "").strip()
        cost = resp._hidden_params.get("response_cost")
        cost_txt = f" (cost ${cost:.6f})" if cost else ""
        print(f"  OK   {model}: {text}{cost_txt}")
        return True
    except Exception as exc:  # noqa: BLE001 - we want any failure reported
        print(f"  FAIL {model}: {exc}")
        return False


def check_db() -> bool:
    import psycopg

    try:
        with psycopg.connect(os.environ["DATABASE_URL"], connect_timeout=5) as conn:
            ext = conn.execute(
                "SELECT extversion FROM pg_extension WHERE extname = 'vector'"
            ).fetchone()
            schemas = [
                r[0]
                for r in conn.execute(
                    "SELECT schema_name FROM information_schema.schemata "
                    "WHERE schema_name IN ('bronze','silver','gold','rag','ops') ORDER BY 1"
                )
            ]
        if not ext:
            print("  FAIL pgvector extension not installed (was init.sql mounted?)")
            return False
        print(f"  OK   Postgres reachable, pgvector {ext[0]}, schemas: {', '.join(schemas)}")
        return len(schemas) == 5
    except Exception as exc:  # noqa: BLE001
        print(f"  FAIL Postgres: {exc}  -> is 'docker compose up -d' running?")
        return False


def main() -> None:
    results = []
    print("1) OpenAI")
    if os.getenv("OPENAI_API_KEY", "").startswith("sk-") and "..." not in os.environ["OPENAI_API_KEY"]:
        results.append(check_llm(os.getenv("LLM_FAST_MODEL", "openai/gpt-4o-mini")))
    else:
        print("  FAIL OPENAI_API_KEY missing in .env")
        results.append(False)

    print("2) Claude (optional)")
    if os.getenv("ANTHROPIC_API_KEY"):
        results.append(check_llm(os.getenv("CLAUDE_MODEL", "anthropic/claude-haiku-5-5")))
    else:
        print("  SKIP no ANTHROPIC_API_KEY (fine for now)")

    print("3) Database")
    results.append(check_db())

    if all(results):
        print("\nALL CHECKS PASSED - Phase 0 complete.")
    else:
        print("\nSome checks failed - fix the FAIL lines above and re-run.")
        sys.exit(1)


if __name__ == "__main__":
    main()
