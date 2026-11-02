"""Entry point for ``python -m sanita_er_cli`` and the ``sanita-er`` console script."""

from __future__ import annotations

import sys

from sanita_er_cli.cli import run


def main() -> None:
    sys.exit(run())


if __name__ == "__main__":  # pragma: no cover
    main()
