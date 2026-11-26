from __future__ import annotations

import copy
import random
import unittest
from pathlib import Path

from blindroster.analysis import analyze_query, inspect_case
from blindroster.model import parse_case
from blindroster.plans import plan_case
from blindroster.review import review_plan
from blindroster.solver import deletion_conflict

from tests.oracle import conflict_oracle, plan_oracle, query_oracle

ROOT = Path(__file__).resolve().parents[1]


def random_case(seed: int) -> dict:
    rnd = random.Random(seed)
    b = rnd.randint(2, 4)
    n = rnd.randint(2, 4)
    batches = [{"id": f"b{bi}", "codenames": [f"c{bi}_{j}" for j in range(n)]} for bi in range(b)]

    evidence: list[dict] = []
    eid = 0

    def add_evidence(target_list: list[dict]) -> None:
        nonlocal eid
        eid += 1
        kind = rnd.choice(["same", "different", "different", "quota"])
        e: dict[str, object] = {"id": f"ev{eid}", "type": kind}
        if kind in ("same", "different"):
            bi1 = rnd.randrange(b)
            bi2 = rnd.randrange(b)
            e["a"] = {"batch": f"b{bi1}", "codename": f"c{bi1}_{rnd.randrange(n)}"}
            e["b"] = {"batch": f"b{bi2}", "codename": f"c{bi2}_{rnd.randrange(n)}"}
        else:
            xb = rnd.randrange(b)
            yb = rnd.randrange(b)
            xs = rnd.sample(range(n), rnd.randint(1, n))
            ys = rnd.sample(range(n), rnd.randint(1, n))
            e["x"] = {"batch": f"b{xb}", "codenames": [f"c{xb}_{j}" for j in xs]}
            e["y"] = {"batch": f"b{yb}", "codenames": [f"c{yb}_{j}" for j in ys]}
            lo = rnd.randint(0, n)
            e["lo"] = lo
            e["hi"] = rnd.randint(lo, n)
        target_list.append(e)

    base: list[dict] = []
    for _ in range(rnd.randint(0, 8)):
        add_evidence(base)

    cards: list[dict] = []
    for ci in range(rnd.randint(0, 5)):
        card_ev: list[dict] = []
        for _ in range(rnd.randint(0, 2)):
            add_evidence(card_ev)
        cards.append(
            {
                "id": f"card_{ci}",
                "utility": rnd.randint(1, 9),
                "evidence": card_ev,
            }
        )

    queries: list[dict] = []
    for qi in range(rnd.randint(1, 4)):
        sb = rnd.randrange(b)
        tb = rnd.randrange(b)
        queries.append(
            {
                "id": f"q{qi}",
                "source": {"batch": f"b{sb}", "codename": f"c{sb}_{rnd.randrange(n)}"},
                "target_batch": f"b{tb}",
                "k": rnd.choice([1, 1, 2, 2, min(n, 3), n + 1]),
            }
        )

    return {"batches": batches, "base_evidence": base, "cards": cards, "queries": queries}


class DifferentialCoreTests(unittest.TestCase):
    def test_random_target_sets_and_min_witnesses(self) -> None:
        for seed in range(70):
            with self.subTest(seed=seed):
                case = parse_case(random_case(seed))
                subsets: list[list[str]] = [[], [c.cid for c in case.cards]]
                if case.cards:
                    rnd = random.Random(10_000 + seed)
                    subsets.append([c.cid for c in case.cards if rnd.random() < 0.5])

                for cards in subsets:
                    inspection = inspect_case(case, cards)
                    oracle_conflicts = conflict_oracle(case, cards)
                    if oracle_conflicts:
                        self.assertEqual(inspection["status"], "inconsistent")
                        self.assertEqual(
                            set(inspection["conflict_ids"]),
                            set(oracle_conflicts),
                            (seed, cards, inspection["conflict_ids"], oracle_conflicts),
                        )
                        self.assertEqual(
                            set(deletion_conflict(case, cards)),
                            set(oracle_conflicts),
                        )
                        continue

                    self.assertEqual(inspection["status"], "ok")
                    for q in case.queries:
                        with self.subTest(seed=seed, q=q.qid, cards=cards):
                            expected = query_oracle(case, q, cards)
                            actual = analyze_query(case, q, cards, witnesses=True)
                            self.assertEqual(
                                {x["target"]["codename"] for x in actual["identities"]},
                                set(expected),
                            )
                            by_name = {x["target"]["codename"]: x for x in actual["identities"]}
                            for name, flat in expected.items():
                                expected_key = tuple(case.person_names[v] for v in flat)
                                self.assertEqual(tuple(by_name[name]["witness_key"]), expected_key)
                                self.assertEqual(tuple(by_name[name]["witness"]["key"]), expected_key)

    def test_random_plan_selection_against_full_permutations(self) -> None:
        for seed in range(90):
            with self.subTest(seed=seed):
                case = parse_case(random_case(seed))
                result = plan_case(case)
                expected = plan_oracle(case)
                if expected is None:
                    self.assertEqual(result["status"], "infeasible", seed)
                else:
                    self.assertEqual(result["status"], "feasible", seed)
                    self.assertEqual(result["selected_cards"], expected, seed)
                    review = review_plan(case, result)
                    self.assertTrue(review["ok"], review["errors"])

    def test_intro_case_exact_values(self) -> None:
        raw = __import__("json").loads((ROOT / "examples" / "intro.json").read_text(encoding="utf-8"))
        case = parse_case(raw)

        ok = inspect_case(case, [])
        self.assertEqual(ok["status"], "ok")
        q = next(q for q in ok["queries"] if q["query_id"] == "q_A_to_third_k1")
        self.assertEqual(q["possible_count"], 1)
        identity = q["identities"][0]
        self.assertEqual(identity["target"], {"batch": "third", "codename": "z"})
        self.assertEqual(
            identity["witness_key"],
            ["A", "B", "C", "A", "B", "C", "B", "C", "A"],
        )

        bad = inspect_case(case, ["a"])
        self.assertEqual(bad["status"], "inconsistent")
        self.assertEqual(set(bad["conflict_ids"]), {"e1", "e2", "e3", "e4"})

        bad_ab = inspect_case(case, ["a", "b"])
        self.assertEqual(bad_ab["status"], "inconsistent")
        self.assertEqual(set(bad_ab["conflict_ids"]), {"e1", "e2", "e3", "e4"})

        only_b = inspect_case(case, ["b"])
        self.assertEqual(only_b["status"], "ok")
        qb = next(q for q in only_b["queries"] if q["query_id"] == "q_B_to_second_k2")
        self.assertEqual(qb["possible_count"], 1)
        self.assertFalse(qb["enough"])

        self.assertEqual(plan_case(case)["status"], "infeasible")

    def test_check_catches_suboptimal_missing_identity_and_bad_witness(self) -> None:
        raw = {
            "batches": [
                {"id": "first", "codenames": ["A", "B", "C"]},
                {"id": "second", "codenames": ["x", "y", "z"]},
            ],
            "base_evidence": [],
            "cards": [
                {
                    "id": "a",
                    "utility": 5,
                    "evidence": [
                        {"id": "ea", "type": "different", "a": {"batch": "first", "codename": "A"}, "b": {"batch": "second", "codename": "x"}}
                    ],
                },
                {
                    "id": "b",
                    "utility": 5,
                    "evidence": [
                        {"id": "eb", "type": "different", "a": {"batch": "first", "codename": "A"}, "b": {"batch": "second", "codename": "y"}}
                    ],
                },
            ],
            "queries": [{"id": "qA", "source": {"batch": "first", "codename": "A"}, "target_batch": "second", "k": 2}],
        }
        case = parse_case(raw)
        good = plan_case(case)
        self.assertEqual(good["selected_cards"], ["a"])
        self.assertTrue(review_plan(case, good)["ok"])

        suboptimal = copy.deepcopy(good)
        suboptimal["selected_cards"] = ["b"]
        suboptimal["queries"] = [analyze_query(case, case.queries[0], ["b"], witnesses=True)]
        review = review_plan(case, suboptimal)
        self.assertFalse(review["ok"])
        self.assertTrue(any(e["code"] == "not_optimal_or_wrong_tie_break" for e in review["errors"]))

        missing = copy.deepcopy(good)
        missing["queries"][0]["identities"].pop()
        review_missing = review_plan(case, missing)
        self.assertFalse(review_missing["ok"])
        self.assertTrue(any(e["code"] == "missing_possible_identity" for e in review_missing["errors"]))

        wrong = copy.deepcopy(good)
        ident = wrong["queries"][0]["identities"][0]
        ident["witness"]["key"][-1] = "___wrong___"
        review_wrong = review_plan(case, wrong)
        self.assertFalse(review_wrong["ok"])
        self.assertTrue(any(e["code"] == "wrong_witness" for e in review_wrong["errors"]))

        wrong_body = copy.deepcopy(good)
        ident = wrong_body["queries"][0]["identities"][0]
        first_batch = case.batch_ids[0]
        some_codename = case.names_sorted[0][0]
        ident["witness"]["roster"][first_batch][some_codename] = "___wrong_person___"
        review_body = review_plan(case, wrong_body)
        self.assertFalse(review_body["ok"])
        self.assertTrue(any(e["code"] == "wrong_witness" for e in review_body["errors"]))


if __name__ == "__main__":
    unittest.main()
