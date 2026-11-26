from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from .errors import BlindrosterError
from .jsonio import dump_json_text, load_json_file, write_json_file
from .model import parse_case
from .plans import plan_case
from .release import normalize_edges, parse_release_spec, plan_release_pairs
from .review import review_plan
from .store import connect_db, replay, submit_release

DEFAULT_DB = "blindroster.sqlite3"


def _print_json(obj: Any) -> None:
    sys.stdout.write(dump_json_text(obj))
    sys.stdout.write("\n")


def _write_optional(path: str | None, obj: Any) -> None:
    if path:
        write_json_file(path, obj)


def _load_case(path: str) -> Any:
    return parse_case(load_json_file(path))


def _inject_case(request: dict[str, Any], case_path: str | None, request_path: Path) -> dict[str, Any]:
    if case_path:
        request["case"] = load_json_file(case_path)
        return request
    ref = request.get("case_file", request.get("case_path"))
    if isinstance(ref, str) and "case" not in request:
        p = Path(ref)
        if not p.is_absolute():
            beside_request = request_path.parent / p
            if beside_request.exists():
                p = beside_request
        request["case"] = load_json_file(p)
    return request


def _split_cards(values: list[str] | None) -> list[str]:
    if not values:
        return []
    out: list[str] = []
    for value in values:
        for part in str(value).split(","):
            part = part.strip()
            if part:
                out.append(part)
    return out


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m blindroster", description="Local roster reasoning and release ledger")
    sub = parser.add_subparsers(dest="command", required=True)

    p_inspect = sub.add_parser("inspect", help="inspect one case under zero or selected cards")
    p_inspect.add_argument("case")
    p_inspect.add_argument("--cards", action="append", help="comma-separated card IDs; repeatable")
    p_inspect.add_argument("-o", "--output", help="also write UTF-8 JSON to this file")

    p_plan = sub.add_parser("plan", help="choose the best feasible public card set")
    p_plan.add_argument("case")
    p_plan.add_argument("-o", "--output", help="write plan JSON here as well as stdout")

    p_check = sub.add_parser("check", help="verify selection, identities and canonical witnesses")
    p_check.add_argument("case")
    p_check.add_argument("plan")
    p_check.add_argument("-o", "--output")

    p_prelease = sub.add_parser("plan-release", help="plan new (party, card) pairs without committing")
    p_prelease.add_argument("request")
    p_prelease.add_argument("--db")
    p_prelease.add_argument("--case", help="optional CASE.json to inject into the request")
    p_prelease.add_argument("-o", "--output")

    p_release = sub.add_parser("release", help="submit an atomic release batch to SQLite")
    p_release.add_argument("request")
    p_release.add_argument("--db", default=DEFAULT_DB, help=f"SQLite ledger path (default: {DEFAULT_DB})")
    p_release.add_argument("--case", help="optional CASE.json to inject into the request")
    p_release.add_argument("--receipt-file", help="write the returned receipt here after commit")

    p_replay = sub.add_parser("replay", help="audit state and canonical witnesses at a revision")
    p_replay.add_argument("db", nargs="?")
    p_replay.add_argument("--db", dest="db_opt")
    p_replay.add_argument("--revision", "-r", type=int, required=True)
    p_replay.add_argument("--before", action="store_true", help="use facts with revision < N instead of <= N")
    p_replay.add_argument("-o", "--output")

    p_init = sub.add_parser("init-db", help="create the SQLite ledger and revision 0")
    p_init.add_argument("db")
    return parser


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8")

    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        if args.command == "inspect":
            from .analysis import inspect_case

            case = _load_case(args.case)
            card_tokens = _split_cards(args.cards)
            # Keep CLI string tokens; validate_card_ids handles numeric IDs.
            result = inspect_case(case, card_tokens)
            _write_optional(args.output, result)
            _print_json(result)
            return 0

        if args.command == "plan":
            case = _load_case(args.case)
            result = plan_case(case)
            _write_optional(args.output, result)
            _print_json(result)
            return 0

        if args.command == "check":
            case = _load_case(args.case)
            plan = load_json_file(args.plan)
            result = review_plan(case, plan)
            _write_optional(args.output, result)
            _print_json(result)
            return 0 if result.get("ok") else 1

        if args.command == "init-db":
            conn = connect_db(args.db)
            rev = conn.execute("SELECT value FROM meta WHERE key='revision'").fetchone()["value"]
            conn.close()
            result = {"ok": True, "db": args.db, "revision": int(rev)}
            _print_json(result)
            return 0

        if args.command == "plan-release":
            req_path = Path(args.request)
            request = load_json_file(req_path)
            if not isinstance(request, dict):
                raise BlindrosterError("request must be a JSON object")
            _inject_case(request, args.case, req_path)
            spec = parse_release_spec(request)
            fixed: set[tuple[str, Any]] = set()
            db_path = args.db
            if db_path is None and Path(DEFAULT_DB).exists():
                db_path = DEFAULT_DB
            if db_path:
                conn = connect_db(db_path)
                try:
                    for row in conn.execute("SELECT party, card_id FROM edges"):
                        fixed.add((row["party"], json.loads(row["card_id"])))
                finally:
                    conn.close()
            else:
                fixed = normalize_edges(request.get("existing_edges", request.get("seen_edges", [])))
            candidates = request.get("candidate_pairs", request.get("grants", request.get("pairs", [])))
            result = plan_release_pairs(spec, fixed, candidates)
            _write_optional(args.output, result)
            _print_json(result)
            # "infeasible" is a completed planning result, not a usage crash.
            return 0

        if args.command == "release":
            req_path = Path(args.request)
            request = load_json_file(req_path)
            if not isinstance(request, dict):
                raise BlindrosterError("request must be a JSON object")
            _inject_case(request, args.case, req_path)
            receipt = submit_release(args.db, request)
            if args.receipt_file:
                write_json_file(args.receipt_file, receipt)
            _print_json(receipt)
            return 0

        if args.command == "replay":
            db_path = args.db_opt or args.db or DEFAULT_DB
            result = replay(db_path, args.revision, inclusive=not args.before)
            _write_optional(args.output, result)
            _print_json(result)
            return 0

        parser.error(f"unknown command {args.command}")
        return 2
    except BlindrosterError as exc:
        _print_json(exc.to_json())
        return 1
    except KeyError as exc:
        _print_json({"ok": False, "error": "unknown_id", "message": str(exc)})
        return 1
    except (OSError, json.JSONDecodeError) as exc:
        _print_json({"ok": False, "error": "io_or_json_error", "message": str(exc)})
        return 2


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
