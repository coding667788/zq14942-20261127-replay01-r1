from __future__ import annotations

from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Iterable

from .analysis import (
    JointQuery,
    analyze_joint,
    analyze_query,
    joint_meets_k,
    parse_joint_query,
    query_meets_k,
)
from .errors import RequestValidationError
from .jsonio import load_json_file
from .model import Case, QuerySpec, parse_case
from .solver import deletion_conflict, is_consistent


@dataclass(frozen=True)
class Pair:
    party: str
    card: Any
    utility: int

    @property
    def pair_id(self) -> str:
        return f"{self.party}::{self.card}"

    def json(self) -> dict[str, Any]:
        return {"party": self.party, "card": self.card, "utility": self.utility, "pair_id": self.pair_id}


@dataclass
class Alliance:
    aid: str
    members: tuple[str, ...]
    queries: tuple[QuerySpec, ...]
    joint: JointQuery | None = None
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass
class ReleaseSpec:
    case: Case
    parties: tuple[str, ...]
    alliances: tuple[Alliance, ...]
    joint: JointQuery | None
    raw: dict[str, Any]


def _as_case(raw: Any) -> Case:
    if isinstance(raw, Case):
        return raw
    if isinstance(raw, str):
        return parse_case(load_json_file(raw))
    if isinstance(raw, dict):
        return parse_case(raw)
    raise RequestValidationError("release spec needs an embedded 'case' object or case file")


def _party_id(x: Any) -> str:
    if isinstance(x, str) and x:
        return x
    if isinstance(x, dict):
        pid = x.get("id", x.get("party_id", x.get("name")))
        if isinstance(pid, str) and pid:
            return pid
    raise RequestValidationError("party must be a non-empty string or {'id': ...}")


def _query_from(case: Case, ref: Any, index: int) -> QuerySpec:
    if isinstance(ref, QuerySpec):
        return ref
    if isinstance(ref, (str, int)) and not isinstance(ref, bool):
        for q in case.queries:
            if q.qid == ref:
                return q
        raise RequestValidationError(f"unknown query id: {ref}")
    if isinstance(ref, dict):
        qraw = dict(ref)
        qraw.setdefault("id", f"inline_q_{index + 1}")
        tmp = parse_case({**case.raw, "queries": [qraw]}, enforce_limits=False)
        return tmp.queries[0]
    raise RequestValidationError("invalid protected query", details={"query": ref})


def parse_release_spec(raw: dict[str, Any], *, case: Case | None = None) -> ReleaseSpec:
    if not isinstance(raw, dict):
        raise RequestValidationError("release input must be a JSON object")

    case_obj = case
    if case_obj is None:
        case_raw = raw.get("case", raw.get("case_data"))
        if case_raw is None and "batches" in raw:
            # A release envelope may also be a flat CASE.json plus governance keys.
            case_raw = raw
        case_obj = _as_case(case_raw)

    parties_raw = raw.get("parties", raw.get("partners", []))
    if not isinstance(parties_raw, list):
        raise RequestValidationError("'parties' must be a list")
    parties: list[str] = []
    for p in parties_raw:
        pid = _party_id(p)
        if pid not in parties:
            parties.append(pid)

    alliances_raw = raw.get("alliances", raw.get("coalitions", []))
    if not isinstance(alliances_raw, list):
        raise RequestValidationError("'alliances' must be a list")
    if len(alliances_raw) > 10:
        raise RequestValidationError("at most ten alliances are supported")

    alliances: list[Alliance] = []
    seen_aids: set[str] = set()
    derived_parties: list[str] = list(parties)
    for i, araw in enumerate(alliances_raw):
        if not isinstance(araw, dict):
            raise RequestValidationError("alliance must be an object")
        aid = araw.get("id", araw.get("alliance_id", f"alliance_{i + 1}"))
        if not isinstance(aid, str) or aid in seen_aids:
            raise RequestValidationError("alliance id must be unique string", details={"id": aid})
        seen_aids.add(aid)

        members_raw = araw.get("members", araw.get("parties", araw.get("party_ids", [])))
        if not isinstance(members_raw, list) or not members_raw:
            raise RequestValidationError("alliance needs non-empty members")
        members: list[str] = []
        for m in members_raw:
            mid = _party_id(m)
            if mid not in members:
                members.append(mid)
            if mid not in derived_parties:
                derived_parties.append(mid)
        unknown = [m for m in members if parties and m not in parties]
        if unknown:
            raise RequestValidationError("alliance references unknown party", details={"unknown": unknown})

        query_refs: list[Any] = []
        query_keys = (
            "query_id",
            "protected_query_id",
            "query",
            "query_ids",
            "protected_query_ids",
            "queries",
            "protected_queries",
        )
        has_query_configuration = any(key in araw for key in query_keys)
        for key in ("query_id", "protected_query_id"):
            if araw.get(key) is not None:
                query_refs.append(araw[key])
        if araw.get("query") is not None:
            q = araw["query"]
            query_refs.extend(q if isinstance(q, list) else [q])
        for key in ("query_ids", "protected_query_ids", "queries", "protected_queries"):
            qs = araw.get(key)
            if qs is not None:
                if not isinstance(qs, list):
                    raise RequestValidationError(f"{key} must be a list")
                query_refs.extend(qs)

        if not has_query_configuration:
            queries = tuple(case_obj.queries)
        else:
            queries = tuple(_query_from(case_obj, q, qi) for qi, q in enumerate(query_refs))

        alliance_k = araw.get("k", araw.get("threshold", araw.get("minimum_anonymity")))
        if alliance_k is not None:
            if not isinstance(alliance_k, int) or isinstance(alliance_k, bool) or alliance_k < 0:
                raise RequestValidationError("alliance k must be a non-negative integer", details={"id": aid})
            queries = tuple(replace(q, k=alliance_k) for q in queries)

        joint_raw = araw.get("joint_query", araw.get("joint"))
        joint = parse_joint_query(joint_raw, case_obj) if joint_raw is not None else None
        alliances.append(Alliance(aid=aid, members=tuple(members), queries=queries, joint=joint, raw=araw))

    if len(derived_parties) > 6:
        raise RequestValidationError("at most six parties are supported", details={"parties": derived_parties})

    joint = parse_joint_query(raw.get("joint_query", raw.get("joint")), case_obj)
    joint_k = raw.get("joint_k", raw.get("joint_threshold"))
    if joint is not None and joint_k is not None:
        if not isinstance(joint_k, int) or isinstance(joint_k, bool) or joint_k < 0:
            raise RequestValidationError("joint k must be a non-negative integer")
        joint = replace(joint, k=joint_k)
    return ReleaseSpec(
        case=case_obj,
        parties=tuple(derived_parties),
        alliances=tuple(alliances),
        joint=joint,
        raw=raw,
    )


def normalize_edges(edges: Iterable[Any]) -> set[tuple[str, Any]]:
    out: set[tuple[str, Any]] = set()
    for e in edges or ():
        if isinstance(e, dict):
            party = e.get("party", e.get("party_id"))
            card = e.get("card", e.get("card_id"))
            if party is None or card is None:
                raise RequestValidationError("edge needs party and card", details={"edge": e})
            out.add((party, card))
        elif isinstance(e, (tuple, list)) and len(e) == 2:
            out.add((str(e[0]), e[1]))
        else:
            raise RequestValidationError("invalid seen edge", details={"edge": e})
    return out


def parse_pairs(raw_pairs: Any, spec: ReleaseSpec, *, max_pairs: int = 14) -> list[Pair]:
    if raw_pairs is None:
        return []
    if not isinstance(raw_pairs, list):
        raise RequestValidationError("pairs/grants must be a list")
    if len(raw_pairs) > max_pairs:
        raise RequestValidationError("at most 14 candidate (party, card) pairs are supported")

    pairs: list[Pair] = []
    seen: set[tuple[str, Any]] = set()
    for i, item in enumerate(raw_pairs):
        utility: int | None = None
        if isinstance(item, Pair):
            pair = item
            key = (pair.party, pair.card)
        elif isinstance(item, dict):
            party = item.get("party", item.get("party_id", item.get("partner")))
            card = item.get("card", item.get("card_id"))
            if isinstance(item.get("pair"), (list, tuple)) and len(item["pair"]) == 2:
                party, card = item["pair"]
            utility = item.get("utility", item.get("pair_utility"))
            key = (party, card)
            if party not in spec.parties:
                raise RequestValidationError("pair references unknown party", details={"pair": item})
            if card not in spec.case.card_by_id:
                raise RequestValidationError("pair references unknown card", details={"pair": item})
            if utility is None:
                utility = spec.case.card_by_id[card].utility
            if not isinstance(utility, int) or isinstance(utility, bool) or utility <= 0:
                raise RequestValidationError("pair utility must be a positive integer", details={"pair": item})
            pair = Pair(str(party), card, utility)
        elif isinstance(item, str) and "::" in item:
            party, card_text = item.split("::", 1)
            card: Any = card_text
            if card not in spec.case.card_by_id and card_text.lstrip("-").isdigit():
                card = int(card_text)
            if party not in spec.parties or card not in spec.case.card_by_id:
                raise RequestValidationError("invalid pair id", details={"item": item})
            utility = spec.case.card_by_id[card].utility
            pair = Pair(party, card, utility)
            key = (party, card)
        elif isinstance(item, (list, tuple)) and len(item) in (2, 3):
            party, card = item[0], item[1]
            if party not in spec.parties or card not in spec.case.card_by_id:
                raise RequestValidationError("invalid party/card in pair", details={"pair": item})
            if len(item) == 3:
                utility = item[2]
            else:
                utility = spec.case.card_by_id[card].utility
            pair = Pair(str(party), card, int(utility))
            key = (pair.party, pair.card)
        else:
            raise RequestValidationError("invalid (party, card) pair", details={"item": item})

        if key in seen:
            continue
        seen.add(key)
        pairs.append(pair)
    return pairs


def known_cards(members: Iterable[str], edges: set[tuple[str, Any]]) -> list[Any]:
    ms = set(members)
    cards = {card for party, card in edges if party in ms}
    return sorted(cards, key=lambda x: x if isinstance(x, str) else str(x))


def evaluate_alliance(
    spec: ReleaseSpec,
    alliance: Alliance,
    edges: set[tuple[str, Any]],
    *,
    witnesses: bool = True,
) -> dict[str, Any]:
    cards = known_cards(alliance.members, edges)
    case = spec.case
    result: dict[str, Any] = {
        "alliance_id": alliance.aid,
        "members": list(alliance.members),
        "known_cards": cards,
        "consistent": True,
        "safe": True,
        "protected_queries": [],
        "joint": None,
    }

    if not is_consistent(case, cards):
        conflicts = deletion_conflict(case, cards)
        result.update(
            {
                "consistent": False,
                "safe": False,
                "conflict_ids": conflicts,
                "conflict_ids_ascending": sorted(conflicts, key=lambda x: str(x)),
            }
        )
        return result

    safe = True
    qresults: list[dict[str, Any]] = []
    for q in alliance.queries:
        if witnesses:
            qr = analyze_query(case, q, cards, witnesses=True)
            safe = safe and qr["enough"]
            qresults.append(qr)
        else:
            enough = query_meets_k(case, q, cards)
            safe = safe and enough
            qresults.append({"query_id": q.qid, "k": q.k, "enough": enough})
    result["protected_queries"] = qresults
    result["query_results"] = qresults

    joint = alliance.joint or spec.joint
    if joint is not None:
        if witnesses:
            jr = analyze_joint(case, joint, cards, witnesses=True)
            result["joint"] = jr
            result["joint_answer"] = jr
            result["joint_result"] = jr
            safe = safe and jr["enough"]
        else:
            enough = joint_meets_k(case, joint, cards)
            result["joint"] = {"query_id": joint.qid, "k": joint.k, "enough": enough}
            result["joint_answer"] = result["joint"]
            safe = safe and enough

    result["safe"] = safe
    return result


def evaluate_release(
    spec: ReleaseSpec,
    edges: Iterable[Any],
    extra_pairs: Iterable[Pair] = (),
    *,
    witnesses: bool = True,
) -> dict[str, Any]:
    edge_set = normalize_edges(edges)
    extra = list(extra_pairs)
    for p in extra:
        edge_set.add((p.party, p.card))

    alliance_reports = [evaluate_alliance(spec, a, edge_set, witnesses=witnesses) for a in spec.alliances]
    safe = all(a["safe"] for a in alliance_reports)
    return {
        "safe": safe,
        "alliances": alliance_reports,
        "alliance_reports": alliance_reports,
        "edge_count": len(edge_set),
    }


def release_is_safe(spec: ReleaseSpec, fixed_edges: set[tuple[str, Any]], selected: list[Pair]) -> bool:
    edges = set(fixed_edges)
    edges.update((p.party, p.card) for p in selected)
    report = evaluate_release(spec, edges, witnesses=False)
    return bool(report["safe"])


def plan_release_pairs(
    spec: ReleaseSpec,
    fixed_edges: Iterable[Any],
    candidates: Iterable[Any],
) -> dict[str, Any]:
    fixed = normalize_edges(fixed_edges)
    all_candidates = parse_pairs(candidates, spec)
    # Already-seen pairs are permanently fixed and have zero *new* utility.
    new_candidates = [p for p in all_candidates if (p.party, p.card) not in fixed]
    if len(new_candidates) > 14:
        raise RequestValidationError("at most 14 new candidate pairs are supported")

    if not release_is_safe(spec, fixed, []):
        unsafe_report = evaluate_release(spec, fixed, witnesses=True)
        return {
            "status": "infeasible",
            "selected_pairs": [],
            "selected_grants": [],
            "total_new_utility": 0,
            "report": unsafe_report,
        }

    if release_is_safe(spec, fixed, new_candidates):
        chosen = new_candidates
    else:
        ordered = sorted(new_candidates, key=lambda p: p.pair_id)
        m = len(ordered)
        suffix = [0] * (m + 1)
        for i in range(m - 1, -1, -1):
            suffix[i] = suffix[i + 1] + ordered[i].utility

        best: list[Pair] = []
        best_util = 0
        best_key: tuple[int, int, tuple[str, ...]] | None = None

        def consider(selected: list[Pair], util: int) -> None:
            nonlocal best, best_util, best_key
            ids = tuple(sorted(p.pair_id for p in selected))
            key = (-util, len(ids), ids)
            if best_key is None or key < best_key:
                best_key = key
                best = list(selected)
                best_util = util

        consider([], 0)

        def dfs(i: int, selected: list[Pair], util: int) -> None:
            if util + suffix[i] < best_util:
                return
            if i == m:
                return
            nxt = selected + [ordered[i]]
            if release_is_safe(spec, fixed, nxt):
                consider(nxt, util + ordered[i].utility)
                dfs(i + 1, nxt, util + ordered[i].utility)
            dfs(i + 1, selected, util)

        dfs(0, [], 0)
        chosen = best

    full_report = evaluate_release(spec, fixed, chosen, witnesses=True)
    return {
        "status": "feasible" if full_report["safe"] else "infeasible",
        "selected_pairs": [p.json() for p in chosen],
        "selected_grants": [{"party": p.party, "card": p.card} for p in chosen],
        "total_new_utility": sum(p.utility for p in chosen),
        "pair_count": len(chosen),
        "report": full_report,
    }
