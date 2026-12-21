"""Registry CLI: idempotent seed, no overwrite of operator changes, validation."""

import pytest
from sqlalchemy import text

from dataops_ai.cli import main
from dataops_ai.data_plane import registry_cli


@pytest.fixture
def env(clean_db, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", clean_db)
    monkeypatch.delenv("SCHEDULER_MODE", raising=False)
    return clean_db


def rows(dp_engine, sql):
    with dp_engine.begin() as c:
        return c.execute(text(sql)).all()


def test_seed_values_match_contract_and_are_placeholders(dp):
    p = {
        r.slug: r
        for r in dp.q(
            "select slug, display_name, repo_url, supabase_project_ref, run_metadata_table, "
            "declared_schedule, declared_schedule_interval_seconds as intv, "
            "job_timeout_seconds as tmo, "
            "has_run_id_correlator as corr, freshness_threshold_seconds as fresh, "
            "partial_streak_threshold as streak, is_simulated from pipeline"
        )
    }
    aq, mp = p["air_quality"], p["market_pulse"]
    assert (aq.display_name, aq.run_metadata_table) == (
        "Air Quality Monitoring Platform",
        "air_quality_pipeline_runs",
    )
    assert (aq.declared_schedule, aq.intv, aq.tmo, aq.corr, aq.fresh, aq.streak) == (
        "cron: 7 * * * *",
        3600,
        900,
        True,
        7200,
        3,
    )
    assert (mp.display_name, mp.run_metadata_table) == ("Vietnam Market Pulse", "pipeline_runs")
    assert (mp.intv, mp.tmo, mp.corr, mp.fresh, mp.streak) == (900, 300, False, 4500, 3)
    for r in (aq, mp):
        assert r.repo_url == f"https://example.invalid/{r.slug}"
        assert r.supabase_project_ref == f"unconfigured-{r.slug}" and r.is_simulated is False
    srcs = {
        (r.slug, r.key, r.is_optional)
        for r in dp.q(
            "select p.slug, s.key, s.is_optional from source s "
            "join pipeline p on p.id=s.pipeline_id"
        )
    }
    assert srcs == {
        ("air_quality", "google_aq", True),
        ("air_quality", "open_meteo_cams", False),
        ("market_pulse", "crypto", False),
        ("market_pulse", "exchange", False),
        ("market_pulse", "vnindex", False),
    }
    refs = {
        r.slug: r.ref
        for r in dp.q(
            "select p.slug, c.secret_reference as ref from pipeline_connector_credential c "
            "join pipeline p on p.id=c.pipeline_id"
        )
    }
    assert refs == {
        "air_quality": "AIR_QUALITY_SUPABASE_KEY",
        "market_pulse": "MARKET_PULSE_SUPABASE_KEY",
    }
    assert dp.scalar("select count(*) from sync_state") == 2


def test_seed_is_idempotent_and_never_overwrites_operator_changes(env, capsys):
    assert main(["registry", "seed"]) == 0
    assert "created" in capsys.readouterr().out
    assert main(["registry", "set-freshness", "--slug", "air_quality", "--seconds", "5400"]) == 0
    assert (
        main(
            [
                "registry",
                "set-connector",
                "--slug",
                "air_quality",
                "--project-ref",
                "abcdefghijklmnopqrst",
            ]
        )
        == 0
    )
    assert (
        main(
            [
                "registry",
                "set-credential-ref",
                "--slug",
                "air_quality",
                "--reference",
                "MY_OWN_KEY_NAME",
            ]
        )
        == 0
    )
    assert main(["registry", "seed"]) == 0
    assert capsys.readouterr().out.count("unchanged") == 2
    assert main(["registry", "list"]) == 0
    out = capsys.readouterr().out
    assert "freshness=5400s" in out and "abcdefghijklmnopqrst" in out and "MY_OWN_KEY_NAME" in out
    from sqlalchemy import create_engine

    e = create_engine(env)
    assert rows(e, "select count(*) from pipeline")[0][0] == 2
    assert rows(e, "select count(*) from source")[0][0] == 5
    assert rows(e, "select count(*) from pipeline_connector_credential")[0][0] == 2
    e.dispose()


def test_cli_validation_and_unknown_slug(env, capsys):
    assert main(["registry", "seed"]) == 0
    capsys.readouterr()
    assert main(["registry", "set-freshness", "--slug", "air_quality", "--seconds", "0"]) == 1
    assert main(["registry", "set-freshness", "--slug", "nope", "--seconds", "10"]) == 1
    for bad in ("lowercase", "AB", "MY_SERVICE_ROLE_KEY", "has space"):
        assert (
            main(["registry", "set-credential-ref", "--slug", "air_quality", "--reference", bad])
            == 1
        )
    assert (
        main(["registry", "set-connector", "--slug", "air_quality", "--project-ref", "Bad Ref!"])
        == 1
    )
    with pytest.raises(SystemExit):  # missing required option
        main(["registry", "set-freshness", "--slug", "air_quality"])


def test_validate_reference_unit():
    assert registry_cli.validate_reference("AIR_QUALITY_SUPABASE_KEY") is None
    assert registry_cli.validate_reference("X") is not None
    assert "service_role" in registry_cli.validate_reference("MY_SERVICE_ROLE_KEY")
