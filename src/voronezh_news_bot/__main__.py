"""Позволяет запускать бота командой python -m voronezh_news_bot."""

from __future__ import annotations

import sys

from .cli import main

if __name__ == "__main__":
    sys.exit(main())
