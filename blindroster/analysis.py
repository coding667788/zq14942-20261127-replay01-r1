from __future__ import annotations

from dataclasses import dataclass
from itertools import product
from typing import Any, Iterable

from .model import Case, QuerySpec, Ref
from .solver import deletion_conflict, is_consistent, solve, sorted_ids_asc


def validate_card_ids(case: Case, tokens: Iterable[Any]) -> list[Any]:
    requested: list[Any] = []
    for token in tokens:
        if isinstance(token, str):
            token = token.strip()
            if not token:
                continue
        if token in case.card_by_id:
            cid = token
        elif isinstance(token, str) and token.lstrip("-").isdigit() and int(token) in case.card_by_id:
            cid = int(token)
        else:
            raise KeyError(f"unknown card id: {token!r}")
        if cid not in requested:
            requested.append(cid)
    return sorted_ids_asc(requested)


def analyze_query(
    case: Case,
    query: QuerySpec,
    card_ids: Iterable[Any] = (),
    *,
    witnesses: bool = True,
) -> dict[str, Any]:
    cards = list(card_ids)
    identities: list[dict[str, Any]] = []
    target_bid = query.target_batch
    target_names = case.names_sorted[query.target_bidx]

    for target_name in target_names:
        target_var = case.ref_to_var[(target_bid, target_name)]
        sol = solve(
            case,
            cards,
            assumptions=((query.source.var, target_var),),
            canonical=witnesses,
        )
        if sol is None:
            continue
        item: dict[str, Any] = {
            "target": {"batch": target_bid, "codename": target_name},
            "person": case.person_names[sol.assignment[target_var]],
        }
        if witnesses:
            key_list = list(sol.key)
            item["witness"] = sol.witness
            item["witness_roster"] = sol.witness
            item["canonical_witness"] = sol.witness
            item["witness_key"] = key_list
            item["min_witness"] = key_list
        identities.append(item)

    count = len(identities)
    return {
        "query_id": query.qid,
        "id": query.qid,
        "source": {"batch": query.source.batch, "codename": query.source.codename},
        "target_batch": target_bid,
        "k": query.k,
        "possible_count": count,
        "count": count,
        "enough": count >= query.k,
        "identities": identities,
        "possibilities": identities,
        "possible_identities": identities,
        "targets": [x["target"] for x in identities],
    }


def query_meets_k(case: Case, query: QuerySpec, card_ids: Iterable[Any] = ()) -> bool:
    """Fast threshold test; stop as soon as k possible identities are found."""
    if query.k == 0:
        return True
    cards = list(card_ids)
    found = 0
    for target_name in case.names_sorted[query.target_bidx]:
        target_var = case.ref_to_var[(query.target_batch, target_name)]
        sol = solve(
            case,
            cards,
            assumptions=((query.source.var, target_var),),
            canonical=False,
        )
        if sol is not None:
            found += 1
            if found >= query.k:
                return True
    return False


def inspect_case(case: Case, card_ids: Iterable[Any] | None = None) -> dict[str, Any]:
    cards = validate_card_ids(case, card_ids or ())
    base: dict[str, Any] = {
        "schema": "blindroster-inspect/1",
        "status": "ok",
        "consistent": True,
        "selected_cards": cards,
        "conflict_ids": [],
        "queries": [],
        "all_enough": True,
    }

    if not is_consistent(case, cards):
        conflicts = deletion_conflict(case, cards)
        return {
            "schema": "blindroster-inspect/1",
            "status": "inconsistent",
            "consistent": False,
            "selected_cards": cards,
            "conflict_ids": conflicts,
            "conflict_ids_ascending": sorted_ids_asc(conflicts),
            "queries": [],
            "all_enough": False,
        }

    results = [analyze_query(case, q, cards, witnesses=True) for q in case.queries]
    base["queries"] = results
    base["all_enough"] = all(r["enough"] for r in results)
    return base


@dataclass(frozen=True)
class JointItem:
    source: Ref
    target_batch: str
    target_bidx: int


@dataclass(frozen=True)
class JointQuery:
    qid: Any
    items: tuple[JointItem, ...]
    k: int


def parse_joint_query(raw: Any, case: Case, *, default_k: int = 1) -> JointQuery | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ValueError("joint_query must be an object")

    qid = raw.get("id", raw.get("query_id", "joint"))
    k = raw.get("k", raw.get("threshold", raw.get("minimum", default_k)))
    if not isinstance(k, int) or isinstance(k, bool) or k < 0:
        raise ValueError("joint query k must be a non-negative integer")

    items_raw = raw.get("items", raw.get("queries"))
    items: list[JointItem] = []
    if isinstance(items_raw, list) and items_raw:
        for it in items_raw:
            if not isinstance(it, dict):
                raise ValueError("joint item must be an object")
            source_raw = it.get("source", it.get("from", it.get("ref")))
            if source_raw is None:
                source_raw = {
                    "batch": it.get("source_batch", it.get("from_batch")),
                    "codename": it.get("source_codename", it.get("codename")),
                }
            sb, sn = _batch_name(source_raw)
            source_var = case.ref_to_var[(sb, sn)]
            tb = it.get("target_batch", it.get("target"))
            if isinstance(tb, dict):
                tb = tb.get("batch", tb.get("batch_id"))
            if not isinstance(tb, str) or tb not in case.ref_to_var and tb not in case.batch_ids:
                raise ValueError("joint item target_batch is invalid")
            items.append(JointItem(case.var_ref(source_var), tb, case.batch_ids.index(tb)))
    else:
        sources_raw = raw.get("sources", raw.get("people", raw.get("refs")))
        if sources_raw is None:
            source = raw.get("source")
            sources_raw = [source] if source is not None else []
        if not isinstance(sources_raw, list) or not (1 <= len(sources_raw) <= 3):
            raise ValueError("joint query needs 1 to 3 sources/items")

        common_target = raw.get("target_batch", raw.get("target"))
        targets = raw.get("target_batches", raw.get("targets"))
        if targets is None:
            targets = [common_target] * len(sources_raw)
        if not isinstance(targets, list) or len(targets) != len(sources_raw):
            raise ValueError("target_batches must match sources length")

        for source_raw, tb in zip(sources_raw, targets):
            if isinstance(tb, dict):
                tb = tb.get("batch", tb.get("batch_id"))
            sb, sn = _batch_name(source_raw)
            source_var = case.ref_to_var[(sb, sn)]
            if not isinstance(tb, str) or tb not in case.batch_ids:
                raise ValueError("joint target batch is invalid")
            items.append(JointItem(case.var_ref(source_var), tb, case.batch_ids.index(tb)))

    if not (1 <= len(items) <= 3):
        raise ValueError("at most three people are allowed in a joint query")
    return JointQuery(qid=qid, items=tuple(items), k=k)


def _batch_name(ref_like: Any) -> tuple[str, str]:
    if isinstance(ref_like, dict):
        return (
            ref_like.get("batch", ref_like.get("batch_id")),
            ref_like.get("codename", ref_like.get("name")),
        )
    if isinstance(ref_like, str) and ":" in ref_like:
        a, b = ref_like.split(":", 1)
        return a, b
    if isinstance(ref_like, (list, tuple)) and len(ref_like) == 2:
        return str(ref_like[0]), str(ref_like[1])
    raise ValueError(f"invalid reference: {ref_like!r}")


def joint_meets_k(
    case: Case,
    joint: JointQuery,
    card_ids: Iterable[Any] = (),
) -> bool:
    """Threshold test over *combined* tuples, never a product of per-person counts."""
    if joint.k == 0:
        return True
    cards = tuple(card_ids)
    candidate_lists = [list(case.names_sorted[item.target_bidx]) for item in joint.items]
    count = 0
    for names_tuple in product(*candidate_lists):
        assumptions = []
        for item, target_name in zip(joint.items, names_tuple):
            target_var = case.ref_to_var[(item.target_batch, target_name)]
            assumptions.append((item.source.var, target_var))
        if solve(case, cards, assumptions=assumptions, canonical=False) is not None:
            count += 1
            if count >= joint.k:
                return True
    return False


def analyze_joint(
    case: Case,
    joint: JointQuery,
    card_ids: Iterable[Any] = (),
    *,
    witnesses: bool = True,
) -> dict[str, Any]:
    cards = list(card_ids)
    candidate_lists: list[list[str]] = []
    for item in joint.items:
        candidate_lists.append(list(case.names_sorted[item.target_bidx]))

    tuples_out: list[dict[str, Any]] = []
    for names_tuple in product(*candidate_lists):
        assumptions = []
        tuple_refs: list[dict[str, str]] = []
        target_vars: list[int] = []
        for item, target_name in zip(joint.items, names_tuple):
            target_var = case.ref_to_var[(item.target_batch, target_name)]
            target_vars.append(target_var)
            assumptions.append((item.source.var, target_var))
            tuple_refs.append({"batch": item.target_batch, "codename": target_name})

        sol = solve(case, cards, assumptions=assumptions, canonical=witnesses)
        if sol is None:
            continue
        entry: dict[str, Any] = {
            "tuple": tuple_refs,
            "codenames": list(names_tuple),
            "persons": [case.person_names[sol.assignment[v]] for v in target_vars],
        }
        if witnesses:
            key_list = list(sol.key)
            entry["witness"] = sol.witness
            entry["witness_roster"] = sol.witness
            entry["canonical_witness"] = sol.witness
            entry["witness_key"] = key_list
            entry["min_witness"] = key_list
        tuples_out.append(entry)

    count = len(tuples_out)
    return {
        "query_id": joint.qid,
        "k": joint.k,
        "tuple_count": count,
        "enough": count >= joint.k,
        "tuples": tuples_out,
    }
