from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Hashable

from .errors import CaseValidationError

JsonId = Hashable


def _is_int(x: Any) -> bool:
    return isinstance(x, int) and not isinstance(x, bool)


def _id_key(x: Any) -> Hashable:
    if isinstance(x, (str, int)) and not isinstance(x, bool):
        return x
    raise CaseValidationError("IDs must be JSON strings or integers", details={"id": x})


def byte_key(s: str) -> bytes:
    return s.encode("ascii")


@dataclass(frozen=True)
class Ref:
    batch: str
    codename: str
    var: int


@dataclass
class EvidenceSpec:
    eid: JsonId
    etype: str
    card_id: JsonId | None
    a: Ref | None = None
    b: Ref | None = None
    x_vars: tuple[int, ...] = ()
    y_vars: tuple[int, ...] = ()
    x_batch: str | None = None
    y_batch: str | None = None
    lo: int | None = None
    hi: int | None = None
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass
class Card:
    cid: JsonId
    utility: int
    evidence_ids: tuple[JsonId, ...]
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass
class QuerySpec:
    qid: JsonId
    source: Ref
    target_batch: str
    target_bidx: int
    k: int
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass
class Case:
    raw: dict[str, Any]
    batch_ids: tuple[str, ...]
    n: int
    names_input: tuple[tuple[str, ...], ...]
    names_sorted: tuple[tuple[str, ...], ...]
    var_batch: tuple[int, ...]
    var_name: tuple[str, ...]
    ref_to_var: dict[tuple[str, str], int]
    person_names: tuple[str, ...]
    person_value: dict[str, int]
    witness_vars: tuple[int, ...]
    evidence: tuple[EvidenceSpec, ...]
    evidence_by_id: dict[JsonId, EvidenceSpec]
    cards: tuple[Card, ...]
    card_by_id: dict[JsonId, Card]
    queries: tuple[QuerySpec, ...]

    @property
    def b(self) -> int:
        return len(self.batch_ids)

    @property
    def v_count(self) -> int:
        return self.b * self.n

    def var_ref(self, var: int) -> Ref:
        bi = self.var_batch[var]
        name = self.var_name[var]
        return Ref(self.batch_ids[bi], name, var)

    def ref_json(self, var: int | Ref) -> dict[str, str]:
        if isinstance(var, Ref):
            return {"batch": var.batch, "codename": var.codename}
        r = self.var_ref(var)
        return {"batch": r.batch, "codename": r.codename}


def _as_dict_list_batches(raw: dict[str, Any]) -> list[dict[str, Any]]:
    batches = raw.get("batches", raw.get("followups", raw.get("waves")))
    if batches is None:
        raise CaseValidationError("missing 'batches'")
    out: list[dict[str, Any]] = []
    if isinstance(batches, dict):
        for bid, val in batches.items():
            if isinstance(val, list):
                out.append({"id": bid, "codenames": val})
            elif isinstance(val, dict):
                item = dict(val)
                item.setdefault("id", bid)
                out.append(item)
            else:
                raise CaseValidationError("invalid batch definition", details={"batch": bid})
    elif isinstance(batches, list):
        for i, item in enumerate(batches):
            if isinstance(item, str):
                out.append({"id": f"batch_{i + 1}", "codenames": [item]})
            elif isinstance(item, list):
                out.append({"id": f"batch_{i + 1}", "codenames": item})
            elif isinstance(item, dict):
                out.append(item)
            else:
                raise CaseValidationError(f"batch {i} must be object or list")
    else:
        raise CaseValidationError("'batches' must be a list or object")
    return out


def _batch_id(item: dict[str, Any], index: int) -> str:
    bid = item.get("id", item.get("batch_id", item.get("name", item.get("batch"))))
    if bid is None:
        bid = f"batch_{index + 1}"
    if not isinstance(bid, str) or not bid:
        raise CaseValidationError("batch id must be a non-empty string", details={"id": bid})
    return bid


def _batch_names(item: dict[str, Any]) -> list[str]:
    names = item.get(
        "codenames",
        item.get("members", item.get("names", item.get("codes", item.get("codename")))),
    )
    if isinstance(names, str):
        names = [names]
    if not isinstance(names, list) or not names:
        raise CaseValidationError("batch must contain a non-empty 'codenames' list")
    out: list[str] = []
    for x in names:
        if not isinstance(x, str) or not x:
            raise CaseValidationError("codenames must be non-empty strings")
        if not x.isascii():
            raise CaseValidationError("codenames must be ASCII", details={"codename": x})
        out.append(x)
    if len(set(out)) != len(out):
        raise CaseValidationError("codenames must be unique inside a batch", details={"names": out})
    return out


def parse_ref_value(x: Any, case: Case | None = None) -> tuple[str, str]:
    if isinstance(x, Ref):
        return x.batch, x.codename
    if isinstance(x, dict):
        bid = x.get("batch", x.get("batch_id", x.get("from_batch", x.get("wave"))))
        name = x.get("codename", x.get("name", x.get("code", x.get("member"))))
        if bid is None or name is None:
            raise CaseValidationError("reference needs batch and codename", details={"ref": x})
        if not isinstance(bid, str) or not isinstance(name, str):
            raise CaseValidationError("reference batch/codename must be strings")
        return bid, name
    if isinstance(x, str) and ":" in x:
        bid, name = x.split(":", 1)
        return bid, name
    if isinstance(x, (list, tuple)) and len(x) == 2:
        return str(x[0]), str(x[1])
    raise CaseValidationError("invalid batch-qualified reference", details={"ref": x})


def _ref(x: Any, batch_ids: dict[str, int], ref_to_var: dict[tuple[str, str], int]) -> Ref:
    bid, name = parse_ref_value(x)
    if bid not in batch_ids:
        raise CaseValidationError("reference to unknown batch", details={"batch": bid})
    key = (bid, name)
    if key not in ref_to_var:
        raise CaseValidationError("reference to unknown codename", details={"ref": {"batch": bid, "codename": name}})
    return Ref(bid, name, ref_to_var[key])


def _quota_side(
    value: Any,
    batch_ids: dict[str, int],
    ref_to_var: dict[tuple[str, str], int],
) -> tuple[tuple[int, ...], str]:
    if isinstance(value, dict):
        bid = value.get("batch", value.get("batch_id", value.get("wave")))
        names = value.get(
            "codenames",
            value.get("members", value.get("names", value.get("in", value.get("set")))),
        )
        if names is None:
            single = value.get("codename", value.get("name", value.get("code")))
            if single is not None:
                names = [single]
        if not isinstance(bid, str) or not isinstance(names, list):
            raise CaseValidationError("quota side needs batch and codenames list", details={"side": value})
        refs = [{"batch": bid, "codename": n} for n in names]
    elif isinstance(value, list):
        refs = value
    else:
        refs = [value]

    variables: list[int] = []
    side_batch: str | None = bid if isinstance(value, dict) and isinstance(bid, str) else None
    for r in refs:
        ref = _ref(r, batch_ids, ref_to_var)
        if side_batch is None:
            side_batch = ref.batch
        elif side_batch != ref.batch:
            raise CaseValidationError("X and Y quota sides must each come from one batch", details={"side": value})
        variables.append(ref.var)
    if side_batch is None:
        raise CaseValidationError("quota side needs a batch (an empty list alone is ambiguous)", details={"side": value})
    return tuple(variables), side_batch


def _evidence_type(raw: dict[str, Any]) -> str:
    t = raw.get("type", raw.get("kind", raw.get("relation", raw.get("op"))))
    aliases = {
        "same": "same",
        "same_as": "same",
        "equal": "same",
        "is": "same",
        "=": "same",
        "different": "different",
        "diff": "different",
        "not_same": "different",
        "distinct": "different",
        "!=": "different",
        "quota": "quota",
        "intersection": "quota",
        "intersection_quota": "quota",
        "overlap": "quota",
    }
    if t not in aliases:
        raise CaseValidationError("unknown evidence type", details={"type": t, "evidence": raw})
    return aliases[t]


def _parse_evidence(
    raw: dict[str, Any],
    *,
    card_id: JsonId | None,
    batch_ids: dict[str, int],
    ref_to_var: dict[tuple[str, str], int],
    seen_ids: set[Any],
) -> EvidenceSpec:
    if not isinstance(raw, dict):
        raise CaseValidationError("evidence must be an object", details={"evidence": raw})
    eid = raw.get("id", raw.get("evidence_id"))
    if eid is None:
        raise CaseValidationError("evidence is missing id", details={"evidence": raw})
    eid = _id_key(eid)
    if eid in seen_ids:
        raise CaseValidationError("evidence id is not globally unique", details={"id": eid})
    seen_ids.add(eid)

    etype = _evidence_type(raw)
    if etype in ("same", "different"):
        a_raw = raw.get("a", raw.get("left", raw.get("first", raw.get("x"))))
        b_raw = raw.get("b", raw.get("right", raw.get("second", raw.get("y"))))
        if a_raw is None or b_raw is None:
            refs = raw.get("args")
            if isinstance(refs, list) and len(refs) == 2:
                a_raw, b_raw = refs
        a = _ref(a_raw, batch_ids, ref_to_var)
        b = _ref(b_raw, batch_ids, ref_to_var)
        return EvidenceSpec(eid=eid, etype=etype, card_id=card_id, a=a, b=b, raw=raw)

    x_raw = raw.get("x", raw.get("X", raw.get("left_set")))
    y_raw = raw.get("y", raw.get("Y", raw.get("right_set")))
    if x_raw is None or y_raw is None:
        args = raw.get("args")
        if isinstance(args, list) and len(args) >= 4:
            x_raw, y_raw = args[0], args[1]
    x_vars, xb = _quota_side(x_raw, batch_ids, ref_to_var)
    y_vars, yb = _quota_side(y_raw, batch_ids, ref_to_var)
    lo = raw.get("lo", raw.get("min", raw.get("lower", raw.get("low", raw.get("minimum", raw.get("at_least"))))))
    hi = raw.get("hi", raw.get("max", raw.get("upper", raw.get("high", raw.get("maximum", raw.get("at_most"))))))
    if isinstance(raw.get("args"), list) and len(raw["args"]) == 4 and lo is None:
        lo, hi = raw["args"][2], raw["args"][3]
    if not _is_int(lo) or not _is_int(hi):
        raise CaseValidationError("quota requires integer lo and hi", details={"evidence": raw})
    assert lo is not None and hi is not None
    return EvidenceSpec(
        eid=eid,
        etype="quota",
        card_id=card_id,
        x_vars=x_vars,
        y_vars=y_vars,
        x_batch=xb,
        y_batch=yb,
        lo=lo,
        hi=hi,
        raw=raw,
    )


def parse_case(raw_case: Any, *, enforce_limits: bool = True) -> Case:
    if not isinstance(raw_case, dict):
        raise CaseValidationError("CASE.json must contain a JSON object")
    if "case" in raw_case and isinstance(raw_case["case"], dict) and "batches" not in raw_case:
        raw_case = raw_case["case"]

    batch_items = _as_dict_list_batches(raw_case)
    if not (2 <= len(batch_items) <= 5):
        raise CaseValidationError("expected 2 to 5 batches", details={"batch_count": len(batch_items)})

    batch_ids_list: list[str] = []
    names_input: list[list[str]] = []
    for i, item in enumerate(batch_items):
        if not isinstance(item, dict):
            raise CaseValidationError(f"batch {i} must be an object")
        bid = _batch_id(item, i)
        if bid in batch_ids_list:
            raise CaseValidationError("batch ids must be unique", details={"id": bid})
        batch_ids_list.append(bid)
        names_input.append(_batch_names(item))

    n = len(names_input[0])
    if not (2 <= n <= 8):
        raise CaseValidationError("each batch must contain 2 to 8 codenames", details={"n": n})
    if any(len(x) != n for x in names_input):
        raise CaseValidationError("all batches must have the same number of codenames")

    batch_ids = tuple(batch_ids_list)
    batch_index = {bid: i for i, bid in enumerate(batch_ids)}
    names_sorted = tuple(tuple(sorted(names, key=byte_key)) for names in names_input)

    ref_to_var: dict[tuple[str, str], int] = {}
    var_batch: list[int] = []
    var_name: list[str] = []
    witness_vars: list[int] = []
    for bi, names in enumerate(names_sorted):
        for j, name in enumerate(names):
            var = bi * n + j
            ref_to_var[(batch_ids[bi], name)] = var
            var_batch.append(bi)
            var_name.append(name)
            witness_vars.append(var)

    person_names = tuple(sorted(names_sorted[0], key=byte_key))
    person_value = {name: i for i, name in enumerate(person_names)}

    cards_raw = raw_case.get("cards", [])
    if not isinstance(cards_raw, list):
        raise CaseValidationError("cards must be a list")

    seen_card_ids: set[Any] = set()
    card_utilities: dict[Any, int] = {}
    card_refs: dict[Any, list[Any]] = {}
    for c in cards_raw:
        if not isinstance(c, dict):
            raise CaseValidationError("card must be an object", details={"card": c})
        cid = _id_key(c.get("id", c.get("card_id", c.get("card"))))
        if cid in seen_card_ids:
            raise CaseValidationError("card ids must be unique", details={"id": cid})
        seen_card_ids.add(cid)
        utility = c.get("utility", c.get("weight", c.get("value", c.get("points"))))
        if not _is_int(utility) or utility <= 0:
            raise CaseValidationError("card utility must be a positive integer", details={"id": cid})
        card_utilities[cid] = utility

        refs = c.get("evidence_ids", c.get("evidence_refs", c.get("constraint_ids", [])))
        if refs is None:
            refs = []
        if not isinstance(refs, list):
            raise CaseValidationError("evidence_ids must be a list", details={"id": cid})
        card_refs[cid] = [_id_key(r) for r in refs]

    seen_evidence_ids: set[Any] = set()
    evidence_list: list[EvidenceSpec] = []

    def parse_evidence_list(items: Any, *, default_card_id: Any) -> None:
        if items is None:
            return
        if not isinstance(items, list):
            raise CaseValidationError("evidence must be a list")
        for e in items:
            eid = e.get("id", e.get("evidence_id")) if isinstance(e, dict) else None
            if eid is not None:
                eid = _id_key(eid)
                if eid in seen_evidence_ids:
                    # Same global definition may be exposed through both an
                    # explicit base list and an aggregate evidence pool.
                    continue
            evidence_list.append(
                _parse_evidence(
                    e,
                    card_id=default_card_id,
                    batch_ids=batch_index,
                    ref_to_var=ref_to_var,
                    seen_ids=seen_evidence_ids,
                )
            )

    parse_evidence_list(raw_case.get("base_evidence", raw_case.get("base", [])), default_card_id=None)

    nested_ids_by_card: dict[Any, list[Any]] = {}
    for c in cards_raw:
        cid = _id_key(c.get("id", c.get("card_id", c.get("card"))))
        ev_raw = c.get("evidence", c.get("constraints", c.get("facts", [])))
        if ev_raw is None:
            ev_raw = []
        if not isinstance(ev_raw, list):
            raise CaseValidationError("card evidence must be a list", details={"id": cid})
        before = len(evidence_list)
        parse_evidence_list(ev_raw, default_card_id=cid)
        nested_ids_by_card[cid] = [spec.eid for spec in evidence_list[before:]]

    # Also support a normalized schema where all evidence lives in one global
    # list and card objects refer to IDs through evidence_ids.
    for pool_key in ("evidence", "all_evidence", "constraints", "facts"):
        pool = raw_case.get(pool_key)
        if not isinstance(pool, list):
            continue
        for e in pool:
            owner: Any = None
            if isinstance(e, dict):
                raw_owner = e.get("card_id", e.get("card"))
                if raw_owner is not None:
                    owner = _id_key(raw_owner)
                    if owner not in seen_card_ids:
                        raise CaseValidationError(
                            "evidence names an unknown card",
                            details={"evidence_id": e.get("id"), "card_id": owner},
                        )
            eid_before = e.get("id", e.get("evidence_id")) if isinstance(e, dict) else None
            if eid_before is not None and _id_key(eid_before) in seen_evidence_ids:
                continue
            parse_evidence_list([e], default_card_id=owner)

    evidence = tuple(evidence_list)
    evidence_by_id = {e.eid: e for e in evidence}

    ref_owner: dict[Any, Any] = {}
    for cid, refs in card_refs.items():
        for rid in refs:
            if rid not in evidence_by_id:
                raise CaseValidationError("card references unknown evidence id", details={"card_id": cid, "evidence_id": rid})
            if rid in ref_owner and ref_owner[rid] != cid:
                raise CaseValidationError("evidence id cannot belong to multiple cards", details={"evidence_id": rid})
            ref_owner[rid] = cid

    for eid, cid in ref_owner.items():
        spec = evidence_by_id[eid]
        if spec.card_id is not None and spec.card_id != cid:
            raise CaseValidationError("evidence is both nested in and referenced by conflicting cards", details={"evidence_id": eid})
        spec.card_id = cid

    cards: list[Card] = []
    for c in cards_raw:
        cid = _id_key(c.get("id", c.get("card_id", c.get("card"))))
        ev_ids: list[JsonId] = []
        for eid in list(nested_ids_by_card.get(cid, [])) + card_refs.get(cid, []):
            if eid not in ev_ids:
                ev_ids.append(eid)
        cards.append(Card(cid=cid, utility=card_utilities[cid], evidence_ids=tuple(ev_ids), raw=c))

    queries_raw = raw_case.get("queries", [])
    if queries_raw is None:
        queries_raw = []
    if not isinstance(queries_raw, list):
        raise CaseValidationError("queries must be a list")
    queries: list[QuerySpec] = []
    seen_qids: set[Any] = set()
    for qi, q in enumerate(queries_raw):
        if not isinstance(q, dict):
            raise CaseValidationError("query must be an object", details={"query": q})
        qid = q.get("id", q.get("query_id", f"q{qi + 1}"))
        qid = _id_key(qid)
        if qid in seen_qids:
            raise CaseValidationError("query ids must be unique", details={"id": qid})
        seen_qids.add(qid)

        source_raw = q.get("source", q.get("from", q.get("ref")))
        if source_raw is None:
            sb = q.get("source_batch", q.get("from_batch"))
            sc = q.get("source_codename", q.get("codename", q.get("name")))
            source_raw = {"batch": sb, "codename": sc}
        source = _ref(source_raw, batch_index, ref_to_var)

        target_batch = q.get("target_batch", q.get("target", q.get("to_batch", q.get("target_wave"))))
        if isinstance(target_batch, dict):
            target_batch = target_batch.get("batch", target_batch.get("batch_id"))
        if not isinstance(target_batch, str) or target_batch not in batch_index:
            raise CaseValidationError("query target_batch must name a batch", details={"query": qid})
        k = q.get(
            "k",
            q.get("k_min", q.get("min_k", q.get("k_anonymity", q.get("anonymity", q.get("minimum", q.get("minimum_anonymity", q.get("threshold", 1))))))),
        )
        if not _is_int(k) or k < 0:
            raise CaseValidationError("query k must be a non-negative integer", details={"query": qid, "k": k})
        queries.append(
            QuerySpec(
                qid=qid,
                source=source,
                target_batch=target_batch,
                target_bidx=batch_index[target_batch],
                k=k,
                raw=q,
            )
        )

    if enforce_limits:
        if len(cards) > 14:
            raise CaseValidationError("at most 14 cards are supported", details={"cards": len(cards)})
        if len(evidence) > 40:
            raise CaseValidationError("at most 40 evidence constraints are supported", details={"evidence": len(evidence)})
        if len(queries) > 12:
            raise CaseValidationError("at most 12 queries are supported", details={"queries": len(queries)})

    return Case(
        raw=raw_case,
        batch_ids=batch_ids,
        n=n,
        names_input=tuple(tuple(x) for x in names_input),
        names_sorted=names_sorted,
        var_batch=tuple(var_batch),
        var_name=tuple(var_name),
        ref_to_var=ref_to_var,
        person_names=person_names,
        person_value=person_value,
        witness_vars=tuple(witness_vars),
        evidence=evidence,
        evidence_by_id=evidence_by_id,
        cards=tuple(cards),
        card_by_id={c.cid: c for c in cards},
        queries=tuple(queries),
    )
