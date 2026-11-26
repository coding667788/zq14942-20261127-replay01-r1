from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .errors import RequestIdConflict, RequestValidationError, RevisionConflict, UnsafeRelease
from .jsonio import content_hash
from .release import (
    Pair,
    evaluate_release,
    parse_pairs,
    parse_release_spec,
    plan_release_pairs,
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);
INSERT OR IGNORE INTO meta(key, value) VALUES ('revision', '0');

CREATE TABLE IF NOT EXISTS batches (
  revision INTEGER PRIMARY KEY,
  request_id TEXT NOT NULL UNIQUE,
  parent_revision INTEGER NOT NULL,
  content_hash TEXT NOT NULL,
  request_json TEXT NOT NULL,
  receipt_json TEXT NOT NULL,
  case_json TEXT,
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS edges (
  party TEXT NOT NULL,
  card_id TEXT NOT NULL,
  first_revision INTEGER NOT NULL,
  request_id TEXT NOT NULL,
  PRIMARY KEY (party, card_id)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS revocations (
  party TEXT NOT NULL,
  card_id TEXT NOT NULL,
  revision INTEGER NOT NULL,
  request_id TEXT NOT NULL,
  PRIMARY KEY (party, card_id, revision)
) WITHOUT ROWID;

CREATE INDEX IF NOT EXISTS idx_edges_revision ON edges(first_revision);
CREATE INDEX IF NOT EXISTS idx_revocations_revision ON revocations(revision);
"""


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _crash_point(name: str) -> None:
    """Test-only fault injection.

    Set BLINDROSTER_CRASH=before_commit or after_commit_before_receipt and run
    the CLI in a subprocess. os._exit is the closest portable equivalent to a
    hard process kill at the named point.
    """
    if os.environ.get("BLINDROSTER_CRASH") == name:
        os.write(2, f"[fault-injection] killing process at {name}\n".encode("utf-8"))
        os._exit(88 if name == "before_commit" else 89)


def connect_db(path: str | Path) -> sqlite3.Connection:
    p = Path(path)
    if p.parent and str(p.parent) not in ("", "."):
        p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(p), timeout=60.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=60000")
    conn.execute("PRAGMA synchronous=FULL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.executescript(SCHEMA)
    return conn


def _json_card(card: Any) -> str:
    return json.dumps(card, ensure_ascii=False, sort_keys=True)


def _load_card(value: Any) -> Any:
    if isinstance(value, str):
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            # Tolerate older/raw databases that stored a bare card id text.
            return value
    return value


def submit_release(db_path: str | Path, request: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(request, dict):
        raise RequestValidationError("release request must be a JSON object")
    request_id = request.get("request_id", request.get("id"))
    if not isinstance(request_id, str) or not request_id:
        raise RequestValidationError("request_id must be a non-empty string")
    expected_revision = request.get("expected_revision", request.get("revision"))
    if not isinstance(expected_revision, int) or isinstance(expected_revision, bool) or expected_revision < 0:
        raise RequestValidationError("expected_revision must be a non-negative integer")

    spec = parse_release_spec(request)
    req_hash = content_hash(request)

    conn = connect_db(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")

        old = conn.execute(
            "SELECT revision, content_hash, receipt_json FROM batches WHERE request_id = ?",
            (request_id,),
        ).fetchone()
        if old is not None:
            conn.execute("ROLLBACK")
            if old["content_hash"] != req_hash:
                raise RequestIdConflict(
                    f"request_id {request_id!r} was already used with different content",
                    details={
                        "request_id": request_id,
                        "existing_revision": old["revision"],
                        "existing_content_hash": old["content_hash"],
                        "provided_content_hash": req_hash,
                    },
                )
            return json.loads(old["receipt_json"])

        row = conn.execute("SELECT value FROM meta WHERE key='revision'").fetchone()
        current_revision = int(row["value"])
        if expected_revision != current_revision:
            conn.execute("ROLLBACK")
            raise RevisionConflict(expected_revision, current_revision)

        existing_rows = conn.execute("SELECT party, card_id FROM edges").fetchall()
        existing_edges = {(r["party"], _load_card(r["card_id"])) for r in existing_rows}

        wants_plan = request.get("select_best") is True or request.get("optimize") is True or request.get("mode") == "plan"
        if wants_plan and request.get("candidate_pairs") is not None:
            planned = plan_release_pairs(spec, existing_edges, request.get("candidate_pairs"))
            if planned["status"] != "feasible":
                conn.execute("ROLLBACK")
                raise UnsafeRelease(planned.get("report", planned))
            requested_pairs = parse_pairs(planned["selected_grants"], spec)
        else:
            grants_raw = request.get(
                "grants",
                request.get("pairs", request.get("decisions", request.get("candidate_pairs", []))),
            )
            requested_pairs = parse_pairs(grants_raw, spec)

        if len(requested_pairs) > 14:
            raise RequestValidationError("at most 14 (party, card) pairs may be submitted")

        new_pairs = [p for p in requested_pairs if (p.party, p.card) not in existing_edges]
        already = [p for p in requested_pairs if (p.party, p.card) in existing_edges]

        report = evaluate_release(spec, existing_edges, new_pairs, witnesses=True)
        if not report["safe"]:
            conn.execute("ROLLBACK")
            raise UnsafeRelease(report)

        revocations = _normalize_revocations(request, spec, existing_edges)
        new_revision = current_revision + 1
        now = _utc_now()

        request_json = json.dumps(request, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        receipt = {
            "ok": True,
            "request_id": request_id,
            "revision": new_revision,
            "expected_revision": current_revision,
            "committed_at": now,
            "new_grants": [p.json() for p in new_pairs],
            "already_seen_grants": [p.json() for p in already],
            "revocations": revocations,
            "utility": {
                "new_pair_total": sum(p.utility for p in new_pairs),
                "currency": "card utility per newly seen (party, card) pair",
            },
            "safety": {"safe": True},
            "report": report,
        }
        receipt_json = json.dumps(receipt, ensure_ascii=False, sort_keys=True)

        for p in new_pairs:
            conn.execute(
                "INSERT INTO edges(party, card_id, first_revision, request_id) VALUES (?, ?, ?, ?)",
                (p.party, _json_card(p.card), new_revision, request_id),
            )
        for rev in revocations:
            conn.execute(
                "INSERT OR IGNORE INTO revocations(party, card_id, revision, request_id) VALUES (?, ?, ?, ?)",
                (rev["party"], _json_card(rev["card"]), new_revision, request_id),
            )

        conn.execute(
            """
            INSERT INTO batches(revision, request_id, parent_revision, content_hash,
                                request_json, receipt_json, case_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                new_revision,
                request_id,
                current_revision,
                req_hash,
                request_json,
                receipt_json,
                json.dumps(spec.case.raw, ensure_ascii=False, sort_keys=True),
                now,
            ),
        )
        conn.execute("UPDATE meta SET value=? WHERE key='revision'", (str(new_revision),))

        _crash_point("before_commit")
        conn.execute("COMMIT")
        _crash_point("after_commit_before_receipt")
        return receipt
    except Exception:
        try:
            conn.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        raise
    finally:
        conn.close()


def _normalize_revocations(
    request: dict[str, Any],
    spec,
    existing_edges: set[tuple[str, Any]],
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    raw = request.get("revocations", request.get("withdrawals", []))
    if raw is None:
        raw = []
    if not isinstance(raw, list):
        raise RequestValidationError("revocations must be a list")
    for item in raw:
        if isinstance(item, dict):
            party = item.get("party", item.get("party_id"))
            card = item.get("card", item.get("card_id"))
        elif isinstance(item, (list, tuple)) and len(item) == 2:
            party, card = item
        else:
            raise RequestValidationError("invalid revocation", details={"item": item})
        if (party, card) not in existing_edges:
            # Revoking a never-seen edge is rejected to keep the audit trail clean.
            raise RequestValidationError("cannot revoke a card that party has not seen", details={"item": item})
        out.append({"party": party, "card": card})

    for card in request.get("withdraw_cards", []) if isinstance(request.get("withdraw_cards", []), list) else []:
        for party, c in existing_edges:
            if c == card:
                out.append({"party": party, "card": card})
    # Deduplicate.
    dedup = {(x["party"], _json_card(x["card"])): x for x in out}
    return list(dedup.values())


def current_revision(db_path: str | Path) -> int:
    conn = connect_db(db_path)
    try:
        row = conn.execute("SELECT value FROM meta WHERE key='revision'").fetchone()
        return int(row["value"])
    finally:
        conn.close()


def replay(db_path: str | Path, revision: int, *, inclusive: bool = True) -> dict[str, Any]:
    """Reconstruct members, per-alliance seen card sets and canonical witnesses."""
    if not isinstance(revision, int) or isinstance(revision, bool) or revision < 0:
        raise RequestValidationError("revision must be a non-negative integer")
    conn = connect_db(db_path)
    try:
        op = "<=" if inclusive else "<"
        batches = conn.execute(
            f"SELECT * FROM batches WHERE revision {op} ? ORDER BY revision",
            (revision if inclusive else revision,),
        ).fetchall()
        if not batches:
            return {
                "schema": "blindroster-replay/1",
                "requested_revision": revision,
                "revision": 0,
                "semantics": "committed batches with revision <= requested" if inclusive else "revision < requested",
                "through_revision": 0,
                "members": [],
                "alliances": [],
                "seen_edges": [],
                "active_edges": [],
                "history": [],
            }

        cutoff = batches[-1]["revision"]
        edge_rows = conn.execute(
            f"SELECT party, card_id, first_revision, request_id FROM edges WHERE first_revision {op} ? ORDER BY party, card_id",
            (cutoff if inclusive else revision,),
        ).fetchall()
        seen_edges = [(r["party"], _load_card(r["card_id"])) for r in edge_rows]

        rev_rows = conn.execute(
            f"SELECT party, card_id, revision, request_id FROM revocations WHERE revision {op} ? ORDER BY revision",
            (cutoff if inclusive else revision,),
        ).fetchall()
        revoked = {(r["party"], _load_card(r["card_id"])) for r in rev_rows}
        active_edges = [e for e in seen_edges if e not in revoked]

        latest_request = json.loads(batches[-1]["request_json"])
        spec = parse_release_spec(latest_request)
        report = evaluate_release(spec, seen_edges, witnesses=True)

        history = []
        for r in batches:
            receipt = json.loads(r["receipt_json"])
            history.append(
                {
                    "revision": r["revision"],
                    "request_id": r["request_id"],
                    "parent_revision": r["parent_revision"],
                    "created_at": r["created_at"],
                    "new_grants": receipt.get("new_grants", []),
                    "revocations": receipt.get("revocations", []),
                    "utility": receipt.get("utility", {}),
                }
            )

        return {
            "schema": "blindroster-replay/1",
            "requested_revision": revision,
            "revision": cutoff,
            "semantics": "committed batches with revision <= requested" if inclusive else "revision < requested (expected_revision view)",
            "through_revision": cutoff,
            "members": list(spec.parties),
            "alliances": [
                {
                    "alliance_id": a.aid,
                    "members": list(a.members),
                    "seen_cards": next(x["known_cards"] for x in report["alliances"] if x["alliance_id"] == a.aid),
                }
                for a in spec.alliances
            ],
            "seen_edges": [{"party": p, "card": c} for p, c in seen_edges],
            "active_edges": [{"party": p, "card": c} for p, c in active_edges],
            "revoked_edges": [{"party": p, "card": c} for p, c in sorted(revoked, key=lambda x: str(x))],
            "witness_report": report,
            "history": history,
        }
    finally:
        conn.close()
