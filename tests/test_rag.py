"""Unit tests for Phase 2 logic that doesn't need the database or an API key.

Run:  uv run pytest -q
"""
from datapilot.agents.knowledge import NO_ANSWER, KnowledgeAgent, cited_chunks
from datapilot.llm import Usage
from datapilot.rag.chunker import chunk_markdown
from datapilot.rag.retriever import RetrievedChunk, fuse

DOC = """# Runbook: Example

## Symptoms
Job fails with ExecutorLostFailure.

## Fix
### Immediate
Rerun with G.2X workers.

### Permanent
Enable AQE.
"""


def test_chunker_splits_on_headings_and_keeps_path():
    title, chunks = chunk_markdown(DOC, "example.md")
    assert title == "Runbook: Example"
    assert [c.section for c in chunks] == [
        "Runbook: Example > Symptoms",
        "Runbook: Example > Fix > Immediate",
        "Runbook: Example > Fix > Permanent",
    ]
    assert chunks[1].chunk_id == "example.md#1"
    assert chunks[1].embed_text.startswith("Document: Runbook: Example\nSection:")


def test_chunker_splits_long_sections_with_overlap():
    body = "\n\n".join(f"Paragraph {i} " + "x" * 300 for i in range(10))
    _, chunks = chunk_markdown(f"# T\n\n## Long\n{body}", "long.md", max_chars=1000)
    assert len(chunks) > 1
    assert all(len(c.content) <= 1000 for c in chunks)


def test_rrf_rewards_chunks_found_by_both_searches():
    vec = [("a", "d1", "s", "A", 0.8), ("b", "d1", "s", "B", 0.7)]
    kw = [("b", "d1", "s", "B", 0.5), ("c", "d2", "s", "C", 0.4)]
    result = fuse(vec, kw, k=3)
    assert result[0].chunk_id == "b"          # in both lists -> highest score
    assert result[0].vector_rank == 2 and result[0].keyword_rank == 1


def test_cited_chunks_maps_numbers_to_sources():
    chunks = [RetrievedChunk(str(i), f"d{i}", "s", "c") for i in range(3)]
    assert [c.doc_id for c in cited_chunks("Do X [3]. Then Y [1][3]. Bad [9].", chunks)] == ["d0", "d2"]


def test_agent_refuses_without_calling_llm_when_nothing_relevant():
    weak = [RetrievedChunk("x", "d", "s", "c", similarity=0.05, vector_rank=1)]

    def search(_q, k):
        return weak, Usage()

    def llm(*_a, **_kw):
        raise AssertionError("LLM must not be called")

    result = KnowledgeAgent(search=search, llm=llm, min_similarity=0.25).answer("capital of France?")
    assert result.answer == NO_ANSWER and not result.llm_called
