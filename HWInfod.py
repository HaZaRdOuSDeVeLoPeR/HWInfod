#!/usr/bin/env python3
from __future__ import annotations
import argparse
import logging
from pathlib import Path

from core.config import load_configuration
from core.scheduler import run_service
import collectors.readers
from core.source_registry import get_source_reader, registered_source_readers

ROOT = Path(__file__).resolve().parent


def main() -> int:
    parser = argparse.ArgumentParser(description="System-wide Linux Hardware Info Service")
    parser.add_argument("--config-dir", type=Path, default=ROOT / "config")
    parser.add_argument("--check-config", action="store_true")
    parser.add_argument("--list-readers", action="store_true")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
    )
    if args.list_readers:
        print("\n".join(registered_source_readers()))
        return 0
    if args.check_config:
        _, jobs = load_configuration(args.config_dir)
        for job in jobs:
            get_source_reader(job.reader)
        print(f"Configuration valid: {len(jobs)} enabled source-tier jobs; all readers registered")
        return 0
    return run_service(ROOT, args.config_dir)


if __name__ == "__main__":
    raise SystemExit(main())
