"""Operator CLI: ``python -m dataops_ai.cli create-operator|bootstrap-admin``.

Passwords are never accepted as argv: use --password-stdin or the interactive prompt.
"""

from __future__ import annotations

import argparse
import getpass
import sys

from dataops_ai.api.config import DatabaseSettings
from dataops_ai.bootstrap import OperatorError, bootstrap_admin, create_operator
from dataops_ai.data_plane.db import make_engine, make_session_factory


def _session():
    url = DatabaseSettings().database_url
    if not url:
        raise OperatorError("DATABASE_URL is not set")
    return make_session_factory(make_engine(url))()


def _read_password(from_stdin: bool) -> str:
    if from_stdin:
        return sys.stdin.readline().rstrip("\r\n")
    first = getpass.getpass("Password: ")
    if first != getpass.getpass("Confirm password: "):
        raise OperatorError("passwords do not match")
    return first


def _registry(parser: argparse.ArgumentParser, args: argparse.Namespace) -> int:
    from dataops_ai.data_plane import registry_cli

    needs = {
        "set-freshness": ("slug", "seconds"),
        "set-connector": ("slug", "project_ref"),
        "set-credential-ref": ("slug", "reference"),
    }.get(args.action, ())
    missing = [n for n in needs if getattr(args, n) in (None, "")]
    if missing:
        parser.error(f"registry {args.action} requires: " + ", ".join(missing))
    url = DatabaseSettings().database_url
    if not url:
        print("error: DATABASE_URL is not set", file=sys.stderr)
        return 1
    factory = make_session_factory(make_engine(url))
    return registry_cli.execute(
        factory,
        args.action,
        {
            "slug": args.slug,
            "seconds": args.seconds,
            "project_ref": args.project_ref,
            "reference": args.reference,
        },
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="dataops_ai.cli")
    sub = parser.add_subparsers(dest="command", required=True)
    co = sub.add_parser("create-operator", help="create an operator account")
    co.add_argument("--email", required=True)
    co.add_argument("--role", required=True, choices=["viewer", "operator", "admin"])
    co.add_argument("--recovery-execute", action="store_true")
    co.add_argument("--password-stdin", action="store_true")
    jb = sub.add_parser("jobs", help="list or run scheduled jobs (docs/adr/0007)")
    jb.add_argument("action", choices=["list", "run"])
    jb.add_argument("name", nargs="?")
    jb.add_argument("--manual", action="store_true", help="deliberate one-off outside the owner")
    rg = sub.add_parser("registry", help="manage the pipeline registry (idempotent, no network)")
    rg.add_argument(
        "action", choices=["seed", "list", "set-freshness", "set-connector", "set-credential-ref"]
    )
    rg.add_argument("--slug")
    rg.add_argument("--seconds", type=int)
    rg.add_argument("--project-ref", dest="project_ref")
    rg.add_argument("--reference")
    sub.add_parser("bootstrap-admin", help="create admin from BOOTSTRAP_ADMIN_* env if absent")
    args = parser.parse_args(argv)

    if args.command == "jobs":
        from dataops_ai.jobs.cli import jobs_command

        return jobs_command(args.action, args.name, args.manual)
    if args.command == "registry":
        return _registry(parser, args)
    try:
        if args.command == "create-operator":
            password = _read_password(args.password_stdin)
            with _session() as session:
                account = create_operator(
                    session,
                    email=args.email,
                    password=password,
                    role=args.role,
                    recovery_execute=args.recovery_execute,
                )
                print(f"created operator {account.email} ({account.role})")
        else:
            cfg = DatabaseSettings()
            with _session() as session:
                result = bootstrap_admin(
                    session, cfg.bootstrap_admin_email, cfg.bootstrap_admin_password
                )
            print(f"bootstrap-admin: {result}")
    except OperatorError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
