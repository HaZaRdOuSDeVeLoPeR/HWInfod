from __future__ import annotations
import json
import sys
import collectors.readers  # noqa: F401 - registers the allow-listed readers
from core.models import SourceJobSpec
from core.source_dispatch import collect_source

def main() -> int:
    request = json.load(sys.stdin)
    job = SourceJobSpec(
        device=request["device"],
        source=request["source"],
        tier=request["tier"],
        reader=request["reader"],
        interval_ms=1,
        timeout_ms=1,
        execution="process",
        priority=0,
        locator=request["locator"],
        settings={},
        fields=tuple(request["fields"]),
    )
    result = collect_source(job, request["settings"])
    payload = {name: {"value": metric.value, "unit": metric.unit, "source": metric.source, "duration_ms": metric.duration_ms} for name, metric in result.items()}
    json.dump(payload, sys.stdout, allow_nan=False, separators=(",", ":"))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f"source worker failed: {exc}", file=sys.stderr)
        raise SystemExit(1)
