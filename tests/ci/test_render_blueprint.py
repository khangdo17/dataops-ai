"""The Render blueprint must stay free-tier, build from the repository root and start safely."""

from pathlib import Path

REPO = Path(__file__).resolve().parents[2]


def test_render_blueprint_is_free_and_fail_closed():
    text = (REPO / "render.yaml").read_text()
    lines = {line.strip() for line in text.splitlines()}
    for required in (
        "plan: free",
        "runtime: docker",
        "dockerfilePath: ./backend/Dockerfile",
        "dockerContext: .",
        "healthCheckPath: /healthz",
        'autoDeployTrigger: "off"',
        "- { key: SCHEDULER_MODE, value: \"off\" }",
        '- { key: COLLECTION_ENABLED, value: "false" }',
        '- { key: LLM_LIVE_ENABLED, value: "false" }',
        "- { key: LLM_PROVIDER, value: offline }",
        "- { key: CLIENT_IP_HEADER, value: cf-connecting-ip }",
        "- { key: READINESS_TOKEN, generateValue: true }",
    ):
        assert required in lines, required
    assert "OPENAI_API_KEY" not in text
    assert (REPO / "backend" / "Dockerfile").is_file()
