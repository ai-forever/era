"""Alembic migrations for Era's `core` Postgres schema.

Not imported at runtime: `database.py` points Alembic's `script_location` at
this directory by filesystem path, not by Python import. This `__init__.py`
only makes the non-Python files here (`alembic.ini`, `script.py.mako`) and
the `versions/` revisions reachable through setuptools' package discovery
and `package-data`, so they are actually installed in the built wheel.
"""
