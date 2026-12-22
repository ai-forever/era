"""Back up a stopped Era owner and restore it at its original absolute path."""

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

from era_bundle.backup import main  # noqa: E402

if __name__ == "__main__":
    main()
