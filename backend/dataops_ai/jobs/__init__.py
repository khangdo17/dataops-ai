"""Reusable job services (maintenance now; collectors/detection in later phases).

A job is a plain, idempotent Python function. It never knows who invoked it: the in-process
APScheduler (local mode), a GitHub Actions cron calling the CLI (external mode), or an operator
(`--manual`) all go through `runner.run_job`, which owns locking and result reporting.
See docs/adr/0007-scheduler-execution-modes.md.
"""
