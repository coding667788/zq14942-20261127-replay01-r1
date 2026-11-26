from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache
from itertools import permutations
from typing import Any, Iterable, Sequence

from .model import Case, JsonId


def active_evidence_ids(case: Case, card_ids: Iterable[JsonId] | None = None) -> set[JsonId]:
    """Base evidence plus all evidence carried by the selected cards."""
    chosen = set(card_ids or ())
    ids: set[JsonId] = set()
    for e in case.evidence:
        if e.card_id is None or e.card_id in chosen:
            ids.add(e.eid)
    return ids


_INTEGER_RE = re.compile(r"^-?\d+$")


def id_order_key(x: Any) -> tuple[Any, ...]:
    """Deterministic ID order.

    Integer IDs sort numerically. String IDs whose text is an integer also sort
    numerically; all other strings use UTF-8/ASCII byte order.
    """
    if isinstance(x, bool):
        return (2, 0, str(x).encode("utf-8"))
    if isinstance(x, int):
        return (0, x, b"")
    s = str(x)
    if _INTEGER_RE.match(s):
        return (0, int(s), b"")
    return (1, 0, s.encode("utf-8"))


def sorted_ids_desc(ids: Iterable[Any]) -> list[Any]:
    return sorted(ids, key=id_order_key, reverse=True)


def sorted_ids_asc(ids: Iterable[Any]) -> list[Any]:
    return sorted(ids, key=id_order_key)


@lru_cache(maxsize=8)
def permutations_for(n: int) -> tuple[tuple[int, ...], ...]:
    # itertools emits lexicographic tuple order for an ascending input range.
    return tuple(permutations(range(n)))


@lru_cache(maxsize=None)
def permutations_with_fixed(n: int, position: int, value: int) -> tuple[tuple[int, ...], ...]:
    return tuple(p for p in permutations_for(n) if p[position] == value)


@dataclass
class Solution:
    assignment: tuple[int, ...]
    key: tuple[str, ...]
    witness: dict[str, Any]


BinaryConstraint = tuple[str, int, int, int, int]
QuotaConstraint = tuple[tuple[int, ...], tuple[int, ...], int, int, int, int, JsonId]


class RosterDFS:
    """Backtracking join of batch permutations.

    The solver never builds the ``(n!) ** batches`` Cartesian product.  It
    tries permutations one batch at a time and rejects a partial roster as soon
    as all batches touched by a binary/quota constraint have been assigned.
    Batch order plus lexicographically ascending permutations also makes the
    first complete roster the required minimum witness.
    """

    def __init__(
        self,
        case: Case,
        evidence_ids: set[JsonId] | frozenset[JsonId],
        assumptions: Sequence[tuple[int, int]] = (),
    ):
        self.case = case
        self.n = case.n
        self.b = case.b
        self.evidence_ids = set(evidence_ids)

        self.binary_at: list[list[BinaryConstraint]] = [[] for _ in range(self.b)]
        self.quota_at: list[list[QuotaConstraint]] = [[] for _ in range(self.b)]
        self.bad = False

        for e in case.evidence:
            if e.eid not in evidence_ids:
                continue
            if e.etype in ("same", "different"):
                assert e.a is not None and e.b is not None
                v1, v2 = e.a.var, e.b.var
                b1, b2 = v1 // self.n, v2 // self.n
                bc: BinaryConstraint = (e.etype, v1, v2, b1, b2)
                self.binary_at[max(b1, b2)].append(bc)
            elif e.etype == "quota":
                xb = case.batch_ids.index(e.x_batch) if e.x_batch is not None else e.x_vars[0] // self.n
                yb = case.batch_ids.index(e.y_batch) if e.y_batch is not None else e.y_vars[0] // self.n
                lo = e.lo if e.lo is not None else 0
                hi = e.hi if e.hi is not None else self.n
                if lo < 0 or hi < 0 or lo > hi or lo > self.n:
                    self.bad = True
                    continue
                qc: QuotaConstraint = (e.x_vars, e.y_vars, xb, yb, lo, hi, e.eid)
                self.quota_at[max(xb, yb)].append(qc)

        for v1, v2 in assumptions:
            b1, b2 = v1 // self.n, v2 // self.n
            self.binary_at[max(b1, b2)].append(("same", v1, v2, b1, b2))

        self.perms = permutations_for(self.n)

    def _valid_extension(self, bi: int, roster_batches: list[tuple[int, ...] | None]) -> bool:
        n = self.n
        for kind, v1, v2, b1, b2 in self.binary_at[bi]:
            p1 = roster_batches[b1]
            p2 = roster_batches[b2]
            assert p1 is not None and p2 is not None
            val1 = p1[v1 - b1 * n]
            val2 = p2[v2 - b2 * n]
            if kind == "same":
                if val1 != val2:
                    return False
            elif val1 == val2:
                return False

        for x_vars, y_vars, xb, yb, lo, hi, _eid in self.quota_at[bi]:
            px = roster_batches[xb]
            py = roster_batches[yb]
            assert px is not None and py is not None
            sx = {px[v - xb * n] for v in x_vars}
            sy = {py[v - yb * n] for v in y_vars}
            count = len(sx & sy)
            if count < lo or count > hi:
                return False
        return True

    def _candidate_permutations(
        self, bi: int, roster: list[tuple[int, ...] | None]
    ) -> tuple[Sequence[tuple[int, ...]] | None, list[int] | None]:
        """Derive prior-batch equality/inequality domains and narrow permutation scan."""
        n = self.n
        full = (1 << n) - 1
        allowed = [full] * n

        for kind, v1, v2, b1, b2 in self.binary_at[bi]:
            if b1 == bi and b2 < bi:
                pos = v1 - bi * n
                other = roster[b2]
                assert other is not None
                other_value = other[v2 - b2 * n]
            elif b2 == bi and b1 < bi:
                pos = v2 - bi * n
                other = roster[b1]
                assert other is not None
                other_value = other[v1 - b1 * n]
            else:
                # Internal same-batch constraints are checked on the full permutation.
                continue

            if kind == "same":
                allowed[pos] &= 1 << other_value
            else:
                allowed[pos] &= full & ~(1 << other_value)
            if allowed[pos] == 0:
                return None, None

        fixed: tuple[int, int] | None = None
        for pos, mask in enumerate(allowed):
            if mask.bit_count() == 1:
                fixed = (pos, mask.bit_length() - 1)
                break
        if fixed is None:
            return self.perms, allowed
        return permutations_with_fixed(n, fixed[0], fixed[1]), allowed

    def search(self) -> list[tuple[int, ...]] | None:
        if self.bad:
            return None
        roster: list[tuple[int, ...] | None] = [None] * self.b
        first = tuple(range(self.n))

        def dfs(bi: int) -> list[tuple[int, ...]] | None:
            if bi == self.b:
                return roster  # type: ignore[return-value]

            allowed: list[int] | None = None
            if bi == 0:
                candidates: Sequence[tuple[int, ...]] = (first,)
            else:
                maybe_candidates, maybe_allowed = self._candidate_permutations(bi, roster)
                if maybe_candidates is None:
                    roster[bi] = None
                    return None
                candidates = maybe_candidates
                allowed = maybe_allowed

            for perm in candidates:
                if allowed is not None:
                    domain_ok = True
                    for pos, value in enumerate(perm):
                        if not (allowed[pos] & (1 << value)):
                            domain_ok = False
                            break
                    if not domain_ok:
                        continue
                roster[bi] = perm
                if self._valid_extension(bi, roster):
                    found = dfs(bi + 1)
                    if found is not None:
                        return found
            roster[bi] = None
            return None

        return dfs(0)

    def build_solution(self, batches: list[tuple[int, ...]]) -> Solution:
        case = self.case
        assignment: list[int] = []
        key: list[str] = []
        roster: dict[str, dict[str, str]] = {}
        batch_blocks: list[dict[str, Any]] = []
        key_by_batch: list[list[str]] = []

        for bi, bid in enumerate(case.batch_ids):
            perm = batches[bi]
            mapping: dict[str, str] = {}
            entries: list[dict[str, str]] = []
            batch_key: list[str] = []
            for j, person_value in enumerate(perm):
                var = bi * self.n + j
                assignment.append(person_value)
                person = case.person_names[person_value]
                codename = case.var_name[var]
                mapping[codename] = person
                entries.append({"codename": codename, "person": person})
                key.append(person)
                batch_key.append(person)
            roster[bid] = mapping
            key_by_batch.append(batch_key)
            batch_blocks.append({"batch_id": bid, "mapping": entries})

        witness = {
            "key": key,
            "key_by_batch": key_by_batch,
            "roster": roster,
            "batches": batch_blocks,
        }
        return Solution(tuple(assignment), tuple(key), witness)


def solve(
    case: Case,
    card_ids: Iterable[JsonId] | None = None,
    *,
    evidence_ids: Iterable[JsonId] | None = None,
    assumptions: Sequence[tuple[int, int]] = (),
    canonical: bool = True,
) -> Solution | None:
    # canonical is accepted for API compatibility. Batch-order DFS always
    # returns the canonical minimum witness, which is also fine for feasibility.
    _ = canonical
    ids = active_evidence_ids(case, card_ids) if evidence_ids is None else set(evidence_ids)
    solver = RosterDFS(case, ids, assumptions)
    batches = solver.search()
    if batches is None:
        return None
    return solver.build_solution(batches)


def is_consistent(
    case: Case,
    card_ids: Iterable[JsonId] | None = None,
    *,
    evidence_ids: Iterable[JsonId] | None = None,
    assumptions: Sequence[tuple[int, int]] = (),
) -> bool:
    return solve(case, card_ids, evidence_ids=evidence_ids, assumptions=assumptions) is not None


def deletion_conflict(
    case: Case,
    card_ids: Iterable[JsonId] | None = None,
) -> list[JsonId]:
    """Greedy high-to-low deletion explanation.

    Start with every active evidence ID. For IDs in descending order, remove it
    for a trial. If the remaining set is still inconsistent, commit that
    removal; otherwise restore the ID. Return the retained contradiction core in
    descending ID order.
    """
    current = active_evidence_ids(case, card_ids)
    if is_consistent(case, evidence_ids=current):
        return []

    for eid in sorted_ids_desc(list(current)):
        trial = set(current)
        trial.discard(eid)
        if not is_consistent(case, evidence_ids=trial):
            current = trial
    return sorted_ids_desc(current)
