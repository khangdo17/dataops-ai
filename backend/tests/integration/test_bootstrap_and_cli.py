import io

from sqlalchemy import select

from dataops_ai import cli
from dataops_ai.api.auth.passwords import verify_password
from dataops_ai.bootstrap import bootstrap_admin
from dataops_ai.data_plane.models import OperatorAccount
from tests.conftest import STRONG_PASSWORD
from tests.integration.conftest import login


def test_bootstrap_creates_admin_without_recovery_scope(app, client):
    with app.state.session_factory() as s:
        assert bootstrap_admin(s, "Boss@Example.test", STRONG_PASSWORD) == "created"
        acct = s.scalar(select(OperatorAccount))
        assert acct.email == "boss@example.test" and acct.role == "admin"
        assert acct.recovery_execute_scope is False
    assert login(client, email="boss@example.test").status_code == 200


def test_bootstrap_idempotent_and_never_overwrites(app):
    with app.state.session_factory() as s:
        bootstrap_admin(s, "boss@example.test", STRONG_PASSWORD)
        old_hash = s.scalar(select(OperatorAccount.password_hash))
        assert bootstrap_admin(s, "boss@example.test", "a-completely-different-pw") == "exists"
        s.expire_all()
        assert s.scalar(select(OperatorAccount.password_hash)) == old_hash
        assert len(s.scalars(select(OperatorAccount)).all()) == 1


def test_bootstrap_skipped_unless_both_set(app):
    with app.state.session_factory() as s:
        assert bootstrap_admin(s, None, STRONG_PASSWORD) == "skipped"
        assert bootstrap_admin(s, "a@example.test", None) == "skipped"
        assert s.scalar(select(OperatorAccount)) is None


def test_cli_create_operator_password_from_stdin(app, clean_db, monkeypatch, capsys):
    monkeypatch.setenv("DATABASE_URL", clean_db)
    monkeypatch.setattr("sys.stdin", io.StringIO(STRONG_PASSWORD + "\n"))
    code = cli.main(
        [
            "create-operator",
            "--email",
            "ops@example.test",
            "--role",
            "admin",
            "--recovery-execute",
            "--password-stdin",
        ]
    )
    assert code == 0
    assert STRONG_PASSWORD not in capsys.readouterr().out
    with app.state.session_factory() as s:
        acct = s.scalar(select(OperatorAccount))
        assert acct.role == "admin" and acct.recovery_execute_scope is True
        assert verify_password(acct.password_hash, STRONG_PASSWORD)


def test_cli_rejects_duplicates_weak_passwords_and_bad_flag_combo(
    app, clean_db, monkeypatch, capsys
):
    monkeypatch.setenv("DATABASE_URL", clean_db)

    def run(*args, pw=STRONG_PASSWORD):
        monkeypatch.setattr("sys.stdin", io.StringIO(pw + "\n"))
        return cli.main(["create-operator", "--password-stdin", *args])

    assert run("--email", "a@example.test", "--role", "viewer") == 0
    assert run("--email", "a@example.test", "--role", "viewer") == 1
    assert run("--email", "b@example.test", "--role", "viewer", pw="short") == 1
    assert run("--email", "c@example.test", "--role", "viewer", "--recovery-execute") == 1
    assert run("--email", "not-an-email", "--role", "viewer") == 1
    capsys.readouterr()


def test_cli_bootstrap_admin_subcommand(app, clean_db, monkeypatch, capsys):
    monkeypatch.setenv("DATABASE_URL", clean_db)
    monkeypatch.setenv("BOOTSTRAP_ADMIN_EMAIL", "boss@example.test")
    monkeypatch.setenv("BOOTSTRAP_ADMIN_PASSWORD", STRONG_PASSWORD)
    assert cli.main(["bootstrap-admin"]) == 0
    assert cli.main(["bootstrap-admin"]) == 0
    out = capsys.readouterr().out
    assert "created" in out and "exists" in out and STRONG_PASSWORD not in out
