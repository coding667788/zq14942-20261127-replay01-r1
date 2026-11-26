from __future__ import annotations

from itertools import permutations, product
from typing import Any, Iterable

from blindroster.model import Case
from blindroster.solver import sorted_ids_desc


def all_rosters(case: Case):
    """Exhaustive Cartesian oracle. Tests only; production code never calls this."""
    n = case.n
    first = (tuple(range(n)),)
    other = list(permutations(range(n)))
    batches = [first] + [other for _ in range(case.b - 1)]
    yield from product(*batches)


def value_of(case: Case, roster, var: int) -> int:
    bi = var // case.n
    j = var % case.n
    return roster[bi][j]


def roster_holds(case: Case, roster, active_ids: set[Any], assumptions=()) -> bool:
    for e in case.evidence:
        if e.eid not in active_ids:
            continue
        if e.etype in ("same", "different"):
            assert e.a is not None and e.b is not None
            va = value_of(case, roster, e.a.var)
            vb = value_of(case, roster, e.b.var)
            if e.etype == "same" and va != vb:
                return False
            if e.etype == "different" and va == vb:
                return False
        else:
            assert e.x_vars and e.y_vars
            xb = case.batch_ids.index(e.x_batch)
            yb = case.batch_ids.index(e.y_batch)
            sx = {roster[xb][v - xb * case.n] for v in e.x_vars}
            sy = {roster[yb][v - yb * case.n] for v in e.y_vars}
            count = len(sx & sy)
            if not (e.lo <= count <= e.hi):
                return False
    for v1, v2 in assumptions:
        if value_of(case, roster, v1) != value_of(case, roster, v2):
            return False
    return True


def active_ids(case: Case, cards: Iterable[Any] = ()) -> set[Any]:
    chosen = set(cards)
    return {e.eid for e in case.evidence if e.card_id is None or e.card_id in chosen}


def consistent_oracle(case: Case, cards: Iterable[Any] = ()) -> bool:
    ids = active_ids(case, cards)
    return any(roster_holds(case, r, ids) for r in all_rosters(case))


def query_oracle(case: Case, query, cards: Iterable[Any] = ()) -> dict[Any, tuple[int, ...]]:
    ids = active_ids(case, cards)
    best: dict[Any, tuple[int, ...]] = {}
    for roster in all_rosters(case):
        if not roster_holds(case, roster, ids):
            continue
        source_value = value_of(case, roster, query.source.var)
        perm = roster[query.target_bidx]
        target_index = perm.index(source_value)
        target_name = case.names_sorted[query.target_bidx][target_index]
        flat = tuple(x for batch_perm in roster for x in batch_perm)
        old = best.get(target_name)
        if old is None or flat < old:
            best[target_name] = flat
    return best


def joint_oracle(case: Case, joint, cards: Iterable[Any] = ()) -> dict[tuple[str, ...], tuple[int, ...]]:
    ids = active_ids(case, cards)
    best: dict[tuple[str, ...], tuple[int, ...]] = {}
    for roster in all_rosters(case):
        if not roster_holds(case, roster, ids):
            continue
        names: list[str] = []
        for item in joint.items:
            source_value = value_of(case, roster, item.source.var)
            perm = roster[item.target_bidx]
            idx = perm.index(source_value)
            names.append(case.names_sorted[item.target_bidx][idx])
        key = tuple(names)
        flat = tuple(x for batch_perm in roster for x in batch_perm)
        old = best.get(key)
        if old is None or flat < old:
            best[key] = flat
    return best


def conflict_oracle(case: Case, cards: Iterable[Any] = ()) -> list[Any]:
    current = active_ids(case, cards)
    if any(roster_holds(case, r, current) for r in all_rosters(case)):
        return []
    for eid in sorted_ids_desc(list(current)):
        trial = set(current)
        trial.remove(eid)
        if not any(roster_holds(case, r, trial) for r in all_rosters(case)):
            current = trial
    return sorted_ids_desc(current)


def plan_oracle(case: Case) -> list[Any] | None:
    ordered = sorted(case.cards, key=lambda c: c.cid)
    m = len(ordered)
    best_key = None
    best_cards = None
    for mask in range(1 << m):
        chosen = [ordered[i].cid for i in range(m) if mask & (1 << i)]
        ids = active_ids(case, chosen)
        feasible = False
        for roster in all_rosters(case):
            if roster_holds(case, roster, ids):
                feasible = True
                break
        if not feasible:
            continue
        ok = True
        for q in case.queries:
            targets = query_oracle(case, q, chosen)
            if len(targets) < q.k:
                ok = False
                break
        if not ok:
            continue
        util = sum(case.card_by_id[c].utility for c in chosen)
        lex = tuple(str(c) for c in sorted(chosen, key=lambda x: str(x)))
        key = (-util, len(chosen), lex)
        if best_key is None or key < best_key:
            best_key = key
            best_cards = sorted(chosen, key=lambda x: x if isinstance(x, str) else str(x))
    return best_cards
