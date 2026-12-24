from __future__ import annotations

import math

from dataops_ai.intelligence_plane.providers.offline import (
    DIMENSIONS,
    OfflineEmbedder,
    OfflineLLMClient,
)
from dataops_ai.intelligence_plane.providers.protocols import LLMRequest
from dataops_ai.intelligence_plane.rag.chunker import chunk_markdown

DOC = """# Runbook: run_failed

Intro paragraph about failures.

## What it means
The latest run ended failed.

## Diagnostic steps
1. Read the error summary.

2. Compare with earlier runs.

```
## not a heading inside a fence
```

### Escalation
Escalate to the owner.
"""


def test_chunks_follow_headings_with_breadcrumbs_and_hashes():
    chunks = chunk_markdown(DOC, title="Runbook")
    crumbs = [c.breadcrumb for c in chunks]
    assert "Runbook: run_failed > What it means" in crumbs
    assert "Runbook: run_failed > Diagnostic steps > Escalation" in crumbs
    assert [c.index for c in chunks] == list(range(len(chunks)))
    assert len({c.chunk_hash for c in chunks}) == len(chunks)
    assert any("## not a heading inside a fence" in c.text for c in chunks)
    assert chunks == chunk_markdown(DOC, title="Runbook")  # deterministic


def test_long_sections_split_with_overlap_and_never_cross_headings():
    paras = "\n\n".join(f"Paragraph {i} " + "word " * 40 for i in range(12))
    chunks = chunk_markdown(
        f"# T\n\n## A\n{paras}\n\n## B\nshort", target_tokens=120, overlap_tokens=60
    )
    a = [c for c in chunks if c.breadcrumb.endswith("> A")]
    assert len(a) > 2
    assert any(
        set(x.text.split("\n\n")) & set(y.text.split("\n\n"))
        for x, y in zip(a, a[1:], strict=False)
    )
    assert [c for c in chunks if c.breadcrumb.endswith("> B")][0].text == "short"


def test_hash_changes_only_when_text_changes():
    a = chunk_markdown("# T\n\n## A\nalpha beta", title="T")
    b = chunk_markdown("# T\n\n## A\nalpha beta", title="T")
    c = chunk_markdown("# T\n\n## A\nalpha gamma", title="T")
    assert a[0].chunk_hash == b[0].chunk_hash != c[0].chunk_hash


def test_offline_embedder_is_deterministic_unit_norm_and_lexical():
    e = OfflineEmbedder()
    r = e.embed(
        [
            "connection timeout upstream",
            "connection timeout upstream",
            "totally different cake recipe",
        ]
    )
    v1, v2, v3 = r.vectors
    assert len(v1) == DIMENSIONS == 1536 and v1 == v2
    assert math.isclose(math.sqrt(sum(x * x for x in v1)), 1.0, rel_tol=1e-9)
    cos = lambda a, b: sum(x * y for x, y in zip(a, b, strict=True))  # noqa: E731
    assert cos(v1, v2) > 0.999 and cos(v1, v3) < 0.2
    assert r.usage.input_tokens == 0


def _req(blocks, itype="run_failed"):
    return LLMRequest(
        model="offline",
        system="",
        user="",
        schema_name="x",
        schema={},
        max_output_tokens=10,
        context={"incident_type": itype, "blocks": blocks},
    )


def b(i, typ, text="ConnectTimeout x3", richness="structured"):
    return {"id": f"E{i}", "type": typ, "text": text, "richness": richness}


def test_offline_llm_cites_only_supplied_blocks_and_is_deterministic():
    blocks = [b(1, "incident"), b(2, "triggering_run"), b(3, "run_history")]
    r1 = OfflineLLMClient().generate(_req(blocks))
    r2 = OfflineLLMClient().generate(_req(blocks))
    assert r1.parsed_json == r2.parsed_json and r1.usage.output_tokens == 0
    cited = set(r1.parsed_json["root_cause_hypotheses"][0]["supporting_evidence_ids"])
    assert cited <= {"E1", "E2", "E3"} and "E1" not in cited
    assert "timeout" in r1.parsed_json["root_cause_hypotheses"][0]["statement"]


def test_offline_llm_abstains_without_enough_evidence_and_scopes_connector():
    r = OfflineLLMClient().generate(_req([b(1, "incident"), b(2, "triggering_run")]))
    assert (
        r.parsed_json["outcome"] == "insufficient_evidence"
        and r.parsed_json["root_cause_hypotheses"] == []
    )
    r = OfflineLLMClient().generate(
        _req(
            [b(1, "incident"), b(2, "sync_state", "connection refused"), b(3, "connector")],
            "connector_unavailable",
        )
    )
    assert r.parsed_json["scope"] == "observability" and r.parsed_json["outcome"] == "hypotheses"
