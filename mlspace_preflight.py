"""Validate the Linux interpreter and local-filesystem destination of the data root.

Thin wrapper; see era_bundle/preflight.py for the actual check and its notes
on the SQLite-to-Postgres migration.
"""

from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
# This file sits next to era_bundle/ at the checkout/distribution root. The
# parent candidate is kept only in case this file is ever invoked one level
# below that root (for example, copied out on its own).
for candidate in (HERE, HERE.parent):
    if (candidate / "era_bundle").is_dir():
        sys.path.insert(0, str(candidate))
        break

from era_bundle.preflight import main  # noqa: E402

if __name__ == "__main__":
    main()
