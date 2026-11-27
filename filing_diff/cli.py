"""CLI entry point for running dual-period verification and launching the PO review workbench."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import uvicorn

from .pipeline import run_pair
from .schemas import PairSpec, TaskStatus
from .web import create_app


def _cmd_verify(args: argparse.Namespace) -> int:
    pair_path = Path(args.pair).resolve()
    base_dir = Path(args.base_dir).resolve() if args.base_dir else Path.cwd()
    pair = PairSpec.model_validate_json(pair_path.read_text(encoding="utf-8-sig"))
    report = run_pair(pair, extractor=args.extractor, base_dir=base_dir)

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        report.model_dump_json(indent=2),
        encoding="utf-8",
    )

    summary = {
        "report_id": report.report_id,
        "pair_id": report.pair_id,
        "extractor": report.extractor_name,
        "status": report.status.value,
        "error": report.error_message,
        "checks": [
            {
                "check_id": r.check_id,
                "verdict": r.system_verdict.value,
                "change_type": r.change_type.value,
                "grounded": r.quote_grounding_passed,
            }
            for r in report.results
        ],
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if report.status == TaskStatus.COMPLETED else 1


def _cmd_serve(args: argparse.Namespace) -> int:
    app = create_app(
        report_dir=Path(args.report_dir).resolve(),
        db_path=Path(args.db).resolve() if args.db else None,
    )
    uvicorn.run(app, host=args.host, port=args.port)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m filing_diff.cli",
        description="SEC 10-K Segment Disclosure Inter-Period Verifier CLI",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_verify = sub.add_parser("verify", help="Run dual-period verification on a PairSpec JSON")
    p_verify.add_argument("--pair", required=True, help="Path to PairSpec JSON")
    p_verify.add_argument(
        "--extractor",
        choices=["deterministic", "baseline", "llm"],
        default="deterministic",
        help="Candidate extractor mode",
    )
    p_verify.add_argument("--out", required=True, help="Output report JSON path")
    p_verify.add_argument("--base-dir", default=None, help="Base directory for relative HTML paths")
    p_verify.set_defaults(func=_cmd_verify)

    p_serve = sub.add_parser("serve", help="Start the Starlette PO Review Workbench")
    p_serve.add_argument("--report-dir", default="artifacts", help="Directory containing report JSONs")
    p_serve.add_argument("--db", default=None, help="SQLite DB path for PO reviews")
    p_serve.add_argument("--host", default="127.0.0.1")
    p_serve.add_argument("--port", type=int, default=8000)
    p_serve.set_defaults(func=_cmd_serve)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
