# -*- coding: utf-8 -*-
"""Fake ``python -m unified_memory.promoter --auto --vault <vault>``."""
import argparse
import sys

from unified_memory import _fake


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--vault", required=True)
    ap.add_argument("--auto", action="store_true", required=True)
    return _fake.run_job(_fake.root_of(ap.parse_args().vault), "promote")


if __name__ == "__main__":
    sys.exit(main())
