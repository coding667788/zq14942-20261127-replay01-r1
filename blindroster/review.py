from __future__ import annotations

from typing import Any

from .analysis import analyze_query
from .model import Case
from .plans import card_lex_list, plan_case
from .solver import solve


def _extract_selected_cards(plan: dict[str, Any]) -> list[Any]:
    for key in ("selected_cards", "cards", "card_ids", "published_cards"):
        value = plan.get(key)
        if isinstance(value, list):
            return list(value)
        if isinstance(value, str) and value:
            return [x.strip() for x in value.split(",") if x.strip()]
    nested = plan.get("plan")
    if isinstance(nested, dict):
        return _extract_selected_cards(nested)
    return []


def _query_blocks(plan: dict[str, Any]) -> list[Any]:
    for key in ("queries", "query_results", "results", "answers"):
        value = plan.get(key)
        if isinstance(value, list):
            return value
        if isinstance(value, dict):
            return list(value.values())
    nested = plan.get("plan")
    if isinstance(nested, dict):
        return _query_blocks(nested)
    return []


def _query_id(block: Any, index: int) -> Any:
    if isinstance(block, dict):
        return block.get("query_id", block.get("id", block.get("query", index)))
    return index


def _identity_target(ident: Any, default_batch: str) -> tuple[str, str] | None:
    if isinstance(ident, str):
        return default_batch, ident
    if not isinstance(ident, dict):
        return None
    target = ident.get("target", ident.get("target_ref", ident.get("ref")))
    if isinstance(target, str) and ":" in target:
        b, c = target.split(":", 1)
        return b, c
    if isinstance(target, dict):
        return target.get("batch", target.get("batch_id", default_batch)), target.get(
            "codename", target.get("name")
        )
    batch = ident.get("target_batch", ident.get("batch", default_batch))
    name = ident.get("codename", ident.get("target_codename", ident.get("name")))
    if name is None:
        return None
    return batch, name


def _identity_witness(ident: Any) -> Any:
    if not isinstance(ident, dict):
        return None
    witness = ident.get("witness", ident.get("canonical_witness", ident.get("witness_roster", ident.get("roster"))))
    if witness is not None:
        return witness
    if any(key in ident for key in ("witness_key", "min_witness", "key", "key_by_batch", "batches")):
        return ident
    return None


def witness_key_from_data(case: Case, data: Any) -> tuple[Any, ...] | None:
    if data is None:
        return None
    if isinstance(data, dict) and ("witness_key" in data or "min_witness" in data):
        data = data.get("witness_key", data.get("min_witness"))
    if isinstance(data, (list, tuple)):
        # Flat key directly.
        if len(data) == case.v_count and all(isinstance(x, str) for x in data):
            return tuple(data)
        # Maybe a batch-block list was passed.
        if data and all(isinstance(x, dict) for x in data):
            parts: list[str] = []
            for bi, bid in enumerate(case.batch_ids):
                block = data[bi]
                entries = block.get("mapping", block.get("entries", []))
                by_name = {e["codename"]: e["person"] for e in entries}
                for name in case.names_sorted[bi]:
                    parts.append(by_name[name])
            return tuple(parts)
    if isinstance(data, dict):
        if "key" in data and isinstance(data["key"], list):
            return tuple(data["key"])
        if "key_by_batch" in data:
            return tuple(x for batch in data["key_by_batch"] for x in batch)
        roster = data.get("roster")
        if isinstance(roster, dict):
            parts = []
            for bi, bid in enumerate(case.batch_ids):
                mapping = roster.get(bid, {})
                for name in case.names_sorted[bi]:
                    parts.append(mapping[name])
            return tuple(parts)
        if all(bid in data for bid in case.batch_ids) and all(isinstance(data.get(bid), dict) for bid in case.batch_ids):
            parts = []
            for bi, bid in enumerate(case.batch_ids):
                mapping = data[bid]
                for name in case.names_sorted[bi]:
                    parts.append(mapping[name])
            return tuple(parts)
        if "batches" in data:
            return witness_key_from_data(case, data["batches"])
    return None


def roster_key_from_data(case: Case, data: Any) -> tuple[Any, ...] | None:
    """Reconstruct a key solely from an explicit roster/mapping body."""
    if isinstance(data, dict):
        roster = data.get("roster")
        if isinstance(roster, dict):
            maps = roster
        elif all(bid in data for bid in case.batch_ids):
            maps = data
        elif "batches" in data:
            return roster_key_from_data(case, data["batches"])
        else:
            return None

        parts: list[str] = []
        for bi, bid in enumerate(case.batch_ids):
            mapping = maps.get(bid, {})
            for name in case.names_sorted[bi]:
                parts.append(mapping[name])
        return tuple(parts)

    if isinstance(data, list) and data and all(isinstance(x, dict) for x in data):
        parts = []
        for bi, bid in enumerate(case.batch_ids):
            block = data[bi]
            entries = block.get("mapping", block.get("entries", []))
            by_name = {e["codename"]: e["person"] for e in entries}
            for name in case.names_sorted[bi]:
                parts.append(by_name[name])
        return tuple(parts)
    return None


def _plan_identity_blocks(qblock: Any) -> list[Any]:
    if not isinstance(qblock, dict):
        return []
    for key in ("identities", "possible_identities", "targets", "options"):
        value = qblock.get(key)
        if isinstance(value, list):
            return value
    return []


def review_plan(case: Case, plan: Any) -> dict[str, Any]:
    errors: list[dict[str, Any]] = []
    if not isinstance(plan, dict):
        return {"ok": False, "errors": [{"code": "plan_not_object", "message": "PLAN.json must be an object"}]}

    expected = plan_case(case)
    claimed_status = plan.get("status", "feasible")
    claimed_raw = _extract_selected_cards(plan)

    try:
        claimed_cards = []
        for cid in claimed_raw:
            if cid not in case.card_by_id:
                errors.append({"code": "unknown_card", "card_id": cid})
            elif cid not in claimed_cards:
                claimed_cards.append(cid)
        claimed_cards = card_lex_list(claimed_cards)
    except Exception as exc:  # pragma: no cover - defensive
        return {"ok": False, "errors": [{"code": "bad_plan", "message": str(exc)}]}

    if expected["status"] == "infeasible":
        if claimed_status != "infeasible" or claimed_cards:
            errors.append(
                {
                    "code": "should_be_infeasible",
                    "message": "case has no feasible card set, but plan does not report infeasible",
                    "expected_status": "infeasible",
                }
            )
        return {"ok": not errors, "valid": not errors, "errors": errors, "expected": {"status": "infeasible"}}

    expected_cards = expected["selected_cards"]
    if claimed_status == "infeasible":
        errors.append(
            {
                "code": "false_infeasible",
                "message": "a feasible optimal plan exists",
                "expected_selected_cards": expected_cards,
            }
        )
    elif claimed_cards != expected_cards:
        errors.append(
            {
                "code": "not_optimal_or_wrong_tie_break",
                "message": "selected cards do not match the maximum-utility/min-card/lexicographic winner",
                "claimed_selected_cards": claimed_cards,
                "expected_selected_cards": expected_cards,
                "claimed_utility": _utility(case, claimed_cards),
                "expected_utility": expected["total_utility"],
            }
        )

    # Verify the identity list and every canonical witness against the claimed set.
    qblocks = _query_blocks(plan)
    by_id: dict[Any, Any] = {}
    for i, block in enumerate(qblocks):
        by_id[_query_id(block, i)] = block

    query_reports: list[dict[str, Any]] = []
    for qi, query in enumerate(case.queries):
        block = by_id.get(query.qid)
        if block is None and qi < len(qblocks):
            block = qblocks[qi]
        if block is None:
            errors.append({"code": "missing_query_result", "query_id": query.qid})
            continue

        actual = analyze_query(case, query, claimed_cards, witnesses=True)
        expected_map = {
            (x["target"]["batch"], x["target"]["codename"]): x for x in actual["identities"]
        }
        claimed_identities = _plan_identity_blocks(block)
        claimed_map: dict[tuple[str, str], Any] = {}
        default_batch = query.target_batch
        for ident in claimed_identities:
            target = _identity_target(ident, default_batch)
            if target is None:
                errors.append({"code": "bad_identity", "query_id": query.qid, "identity": ident})
                continue
            claimed_map[target] = ident

        q_errors: list[dict[str, Any]] = []
        for target, exp_ident in expected_map.items():
            if target not in claimed_map:
                err = {
                    "code": "missing_possible_identity",
                    "query_id": query.qid,
                    "target": {"batch": target[0], "codename": target[1]},
                }
                errors.append(err)
                q_errors.append(err)
                continue
            witness_data = _identity_witness(claimed_map[target])
            try:
                got_key = witness_key_from_data(case, witness_data)
                roster_key = roster_key_from_data(case, witness_data)
            except (KeyError, TypeError, IndexError):
                got_key = None
                roster_key = None
            exp_key = tuple(exp_ident["witness_key"])
            if got_key is None and roster_key is None:
                err = {
                    "code": "missing_witness",
                    "query_id": query.qid,
                    "target": {"batch": target[0], "codename": target[1]},
                }
                errors.append(err)
                q_errors.append(err)
            elif got_key != exp_key or (roster_key is not None and roster_key != exp_key):
                err = {
                    "code": "wrong_witness",
                    "query_id": query.qid,
                    "target": {"batch": target[0], "codename": target[1]},
                    "expected_witness_key": list(exp_key),
                    "claimed_witness_key": list(got_key) if got_key is not None else None,
                    "claimed_roster_key": list(roster_key) if roster_key is not None else None,
                }
                errors.append(err)
                q_errors.append(err)

        for target in claimed_map:
            if target not in expected_map:
                err = {
                    "code": "extra_impossible_identity",
                    "query_id": query.qid,
                    "target": {"batch": target[0], "codename": target[1]},
                }
                errors.append(err)
                q_errors.append(err)

        query_reports.append(
            {
                "query_id": query.qid,
                "expected_possible_count": actual["possible_count"],
                "claimed_identity_count": len(claimed_map),
                "errors": q_errors,
            }
        )

    return {
        "ok": not errors,
        "valid": not errors,
        "errors": errors,
        "query_reports": query_reports,
        "expected": {
            "status": "feasible",
            "selected_cards": expected_cards,
            "total_utility": expected["total_utility"],
            "card_count": expected["card_count"],
        },
    }


def _utility(case: Case, cids: list[Any]) -> int:
    return sum(case.card_by_id[c].utility for c in cids if c in case.card_by_id)
