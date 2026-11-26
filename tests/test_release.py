from __future__ import annotations

import copy
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from blindroster.analysis import analyze_joint, analyze_query, parse_joint_query
from blindroster.errors import RequestIdConflict, RevisionConflict, UnsafeRelease
from blindroster.jsonio import load_json_file
from blindroster.model import parse_case
from blindroster.plans import plan_case
from blindroster.review import review_plan
from blindroster.release import evaluate_release, parse_release_spec
from blindroster.store import current_revision, replay, submit_release

from tests.oracle import joint_oracle, query_oracle
from tests.test_core_diff import random_case

ROOT = Path(__file__).resolve().parents[1]


def write_json(path: Path, obj) -> None:
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")


def run_cli(args: list[str], *, crash: str | None = None):
    env = os.environ.copy()
    env["PYTHONPATH"] = str(ROOT) + os.pathsep + env.get("PYTHONPATH", "")
    if crash:
        env["BLINDROSTER_CRASH"] = crash
    else:
        env.pop("BLINDROSTER_CRASH", None)
    return subprocess.run(
        [sys.executable, "-m", "blindroster", *args],
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        encoding="utf-8",
        timeout=60,
    )


class JointDifferentialTests(unittest.TestCase):
    def test_two_by_two_joint_is_derangement_pairs_and_k3_rejected(self) -> None:
        raw = load_json_file(ROOT / "examples" / "joint_threshold3_rejected.json")
        spec = parse_release_spec(raw)
        self.assertIsNotNone(spec.joint)
        result = analyze_joint(spec.case, spec.joint, [], witnesses=True)
        self.assertEqual(result["tuple_count"], 2)
        self.assertEqual([tuple(x["codenames"]) for x in result["tuples"]], [("x", "y"), ("y", "x")])
        self.assertFalse(result["enough"])
        report = evaluate_release(spec, [])
        self.assertFalse(report["safe"])

    def test_three_person_two_each_does_not_multiply_to_eight(self) -> None:
        raw = {
            "batches": [
                {"id": "first", "codenames": ["A", "B", "C"]},
                {"id": "second", "codenames": ["x", "y", "z"]},
            ],
            "base_evidence": [
                {"id": "dA", "type": "different", "a": {"batch": "first", "codename": "A"}, "b": {"batch": "second", "codename": "x"}},
                {"id": "dB", "type": "different", "a": {"batch": "first", "codename": "B"}, "b": {"batch": "second", "codename": "y"}},
                {"id": "dC", "type": "different", "a": {"batch": "first", "codename": "C"}, "b": {"batch": "second", "codename": "z"}},
            ],
            "queries": [
                {"id": "qA", "source": {"batch": "first", "codename": "A"}, "target_batch": "second", "k": 2},
                {"id": "qB", "source": {"batch": "first", "codename": "B"}, "target_batch": "second", "k": 2},
                {"id": "qC", "source": {"batch": "first", "codename": "C"}, "target_batch": "second", "k": 2},
            ],
        }
        case = parse_case(raw)
        for q in case.queries:
            result = analyze_query(case, q, [], witnesses=False)
            self.assertEqual(result["possible_count"], 2)

        joint = parse_joint_query(
            {
                "sources": [
                    {"batch": "first", "codename": "A"},
                    {"batch": "first", "codename": "B"},
                    {"batch": "first", "codename": "C"},
                ],
                "target_batch": "second",
                "k": 3,
            },
            case,
        )
        result = analyze_joint(case, joint, [], witnesses=True)
        self.assertEqual(result["tuple_count"], 2)
        self.assertEqual(
            {tuple(x["codenames"]) for x in result["tuples"]},
            {("z", "x", "y"), ("y", "z", "x")},
        )
        self.assertFalse(result["enough"])

    def test_random_joint_tuples_match_full_roster_enumeration(self) -> None:
        for seed in range(45):
            raw = random_case(5000 + seed)
            # Joint queries are easiest to construct directly from the parsed case.
            case = parse_case(raw)
            rnd_seed = seed
            sources = []
            for k in range(2 if seed % 3 else 3):
                bi = (seed + k) % case.b
                name = case.names_sorted[bi][(seed * 7 + k) % case.n]
                sources.append({"batch": case.batch_ids[bi], "codename": name})
            joint_raw = {
                "id": "j",
                "sources": sources,
                "target_batch": case.batch_ids[(seed + 1) % case.b],
                "k": 1,
            }
            joint = parse_joint_query(joint_raw, case)
            cards = [c.cid for c in case.cards if (seed + hash(c.cid)) % 2 == 0] if case.cards else []
            with self.subTest(seed=seed):
                expected = joint_oracle(case, joint, cards)
                actual = analyze_joint(case, joint, cards, witnesses=True)
                self.assertEqual(
                    {tuple(x["codenames"]) for x in actual["tuples"]},
                    set(expected),
                )
                for entry in actual["tuples"]:
                    key = tuple(entry["codenames"])
                    expected_flat = expected[key]
                    expected_witness = tuple(case.person_names[v] for v in expected_flat)
                    self.assertEqual(tuple(entry["witness_key"]), expected_witness)


class ReleaseLedgerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.db = self.dir / "ledger.sqlite"
        self.exposure_raw = load_json_file(ROOT / "examples" / "two_party_exposure.json")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_two_parties_individually_safe_but_coalition_exposed(self) -> None:
        spec = parse_release_spec(self.exposure_raw)
        singleton_edges = {("alpha", "not_x")}
        report = evaluate_release(spec, singleton_edges)
        by_id = {a["alliance_id"]: a for a in report["alliances"]}
        self.assertTrue(by_id["alpha_only"]["safe"])
        self.assertTrue(by_id["allowed_coalition"]["safe"])

        both = evaluate_release(spec, {("alpha", "not_x"), ("beta", "not_y")})
        by_id = {a["alliance_id"]: a for a in both["alliances"]}
        self.assertTrue(by_id["alpha_only"]["safe"])
        self.assertTrue(by_id["beta_only"]["safe"])
        self.assertFalse(by_id["allowed_coalition"]["safe"])
        q = by_id["allowed_coalition"]["protected_queries"][0]
        self.assertEqual(q["possible_count"], 1)

        req = copy.deepcopy(self.exposure_raw)
        with self.assertRaises(UnsafeRelease):
            submit_release(self.db, req)
        self.assertEqual(current_revision(self.db), 0)

    def test_idempotent_retry_request_id_conflict_and_occ(self) -> None:
        req1 = copy.deepcopy(self.exposure_raw)
        req1["request_id"] = "req-1"
        req1["grants"] = [{"party": "alpha", "card": "not_x"}]
        receipt1 = submit_release(self.db, req1)
        self.assertEqual(receipt1["revision"], 1)
        self.assertTrue(receipt1["report"]["safe"])

        receipt_retry = submit_release(self.db, copy.deepcopy(req1))
        self.assertEqual(receipt_retry["revision"], 1)
        self.assertEqual(receipt_retry, receipt1)
        self.assertEqual(current_revision(self.db), 1)

        changed = copy.deepcopy(req1)
        changed["grants"] = []
        with self.assertRaises(RequestIdConflict):
            submit_release(self.db, changed)
        self.assertEqual(current_revision(self.db), 1)

        old_req = copy.deepcopy(self.exposure_raw)
        old_req["request_id"] = "req-old"
        old_req["expected_revision"] = 0
        old_req["grants"] = [{"party": "beta", "card": "not_y"}]
        with self.assertRaises(RevisionConflict) as ctx:
            submit_release(self.db, old_req)
        self.assertEqual(ctx.exception.current_revision, 1)

        new_req = copy.deepcopy(old_req)
        new_req["request_id"] = "req-new"
        new_req["expected_revision"] = 1
        with self.assertRaises(UnsafeRelease):
            submit_release(self.db, new_req)
        self.assertEqual(current_revision(self.db), 1)

        import sqlite3

        conn = sqlite3.connect(self.db)
        try:
            edges = conn.execute("SELECT party, card_id FROM edges ORDER BY party").fetchall()
            batches = conn.execute("SELECT COUNT(*) FROM batches").fetchone()[0]
        finally:
            conn.close()
        self.assertEqual(edges, [("alpha", '"not_x"')])
        self.assertEqual(batches, 1)

    def test_multiple_releases_replay_joint_oracle_and_revocation_memory(self) -> None:
        case_raw = {
            "batches": [
                {"id": "b1", "codenames": ["A", "B", "C"]},
                {"id": "b2", "codenames": ["x", "y", "z"]},
            ],
            "base_evidence": [],
            "cards": [
                {
                    "id": "c1",
                    "utility": 2,
                    "evidence": [
                        {"id": "e1", "type": "different", "a": {"batch": "b1", "codename": "A"}, "b": {"batch": "b2", "codename": "x"}}
                    ],
                },
                {
                    "id": "c2",
                    "utility": 3,
                    "evidence": [
                        {"id": "e2", "type": "same", "a": {"batch": "b1", "codename": "C"}, "b": {"batch": "b2", "codename": "z"}}
                    ],
                },
            ],
            "queries": [],
        }
        request = {
            "case": case_raw,
            "parties": ["p1", "p2"],
            "alliances": [{"id": "all", "members": ["p1", "p2"], "queries": []}],
            "joint_query": {
                "id": "joint_AB",
                "sources": [
                    {"batch": "b1", "codename": "A"},
                    {"batch": "b1", "codename": "B"},
                ],
                "target_batch": "b2",
                "k": 1,
            },
        }

        r1 = copy.deepcopy(request)
        r1.update(request_id="m1", expected_revision=0, grants=[{"party": "p1", "card": "c1"}])
        submit_release(self.db, r1)

        r2 = copy.deepcopy(request)
        r2.update(request_id="m2", expected_revision=1, grants=[{"party": "p2", "card": "c2"}])
        submit_release(self.db, r2)

        case = parse_case(case_raw)
        joint = parse_joint_query(request["joint_query"], case)

        replay2 = replay(self.db, 2)
        known = next(a["seen_cards"] for a in replay2["alliances"] if a["alliance_id"] == "all")
        self.assertEqual(known, ["c1", "c2"])
        actual_joint = replay2["witness_report"]["alliances"][0]["joint"]
        expected = joint_oracle(case, joint, known)
        self.assertEqual({tuple(x["codenames"]) for x in actual_joint["tuples"]}, set(expected))
        for entry in actual_joint["tuples"]:
            flat = expected[tuple(entry["codenames"])]
            self.assertEqual(tuple(entry["witness_key"]), tuple(case.person_names[v] for v in flat))

        r3 = copy.deepcopy(request)
        r3.update(
            request_id="m3",
            expected_revision=2,
            grants=[],
            revocations=[{"party": "p1", "card": "c1"}],
        )
        submit_release(self.db, r3)
        replay3 = replay(self.db, 3)
        self.assertEqual(next(a["seen_cards"] for a in replay3["alliances"] if a["alliance_id"] == "all"), ["c1", "c2"])
        self.assertTrue(any(e["party"] == "p1" and e["card"] == "c1" for e in replay3["revoked_edges"]))
        # Yesterday's revoked observation still constrains the canonical witnesses.
        actual_joint3 = replay3["witness_report"]["alliances"][0]["joint"]
        self.assertEqual({tuple(x["codenames"]) for x in actual_joint3["tuples"]}, set(expected))

        before2 = replay(self.db, 2, inclusive=False)
        self.assertEqual(before2["through_revision"], 1)

    def test_hard_kill_before_commit_and_lost_receipt_after_commit(self) -> None:
        case_raw = {
            "batches": [
                {"id": "b1", "codenames": ["A", "B", "C"]},
                {"id": "b2", "codenames": ["x", "y", "z"]},
            ],
            "cards": [
                {
                    "id": "c1",
                    "utility": 1,
                    "evidence": [
                        {"id": "e1", "type": "different", "a": {"batch": "b1", "codename": "A"}, "b": {"batch": "b2", "codename": "x"}}
                    ],
                },
                {
                    "id": "c2",
                    "utility": 1,
                    "evidence": [
                        {"id": "e2", "type": "different", "a": {"batch": "b1", "codename": "A"}, "b": {"batch": "b2", "codename": "y"}}
                    ],
                },
            ],
            "queries": [{"id": "q", "source": {"batch": "b1", "codename": "A"}, "target_batch": "b2", "k": 1}],
        }
        req1 = {
            "request_id": "crash-1",
            "expected_revision": 0,
            "case": case_raw,
            "parties": ["p1"],
            "alliances": [{"id": "a1", "members": ["p1"], "query_id": "q"}],
            "grants": [{"party": "p1", "card": "c1"}],
        }
        req1_path = self.dir / "req1.json"
        write_json(req1_path, req1)

        proc = run_cli(["release", str(req1_path), "--db", str(self.db)], crash="before_commit")
        self.assertEqual(proc.returncode, 88, proc.stdout + proc.stderr)
        self.assertEqual(current_revision(self.db), 0)

        proc = run_cli(["release", str(req1_path), "--db", str(self.db)])
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        receipt = json.loads(proc.stdout)
        self.assertEqual(receipt["revision"], 1)

        req2 = copy.deepcopy(req1)
        req2["request_id"] = "crash-2"
        req2["expected_revision"] = 1
        req2["grants"] = [{"party": "p1", "card": "c2"}]
        req2_path = self.dir / "req2.json"
        receipt_path = self.dir / "receipt2.json"
        write_json(req2_path, req2)

        proc = run_cli(
            ["release", str(req2_path), "--db", str(self.db), "--receipt-file", str(receipt_path)],
            crash="after_commit_before_receipt",
        )
        self.assertEqual(proc.returncode, 89, proc.stdout + proc.stderr)
        self.assertEqual(current_revision(self.db), 2)
        self.assertFalse(receipt_path.exists())

        proc = run_cli(["release", str(req2_path), "--db", str(self.db), "--receipt-file", str(receipt_path)])
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        retry_receipt = json.loads(proc.stdout)
        self.assertEqual(retry_receipt["revision"], 2)
        self.assertTrue(receipt_path.exists())
        self.assertEqual(json.loads(receipt_path.read_text(encoding="utf-8"))["request_id"], "crash-2")

    def test_concurrent_same_old_revision_at_most_one_succeeds(self) -> None:
        base = copy.deepcopy(self.exposure_raw)
        req_a = copy.deepcopy(base)
        req_a["request_id"] = "concurrent-a"
        req_a["expected_revision"] = 0
        req_a["grants"] = [{"party": "alpha", "card": "not_x"}]
        req_b = copy.deepcopy(base)
        req_b["request_id"] = "concurrent-b"
        req_b["expected_revision"] = 0
        req_b["grants"] = [{"party": "beta", "card": "not_y"}]
        pa = self.dir / "a.json"
        pb = self.dir / "b.json"
        write_json(pa, req_a)
        write_json(pb, req_b)

        env = os.environ.copy()
        env["PYTHONPATH"] = str(ROOT) + os.pathsep + env.get("PYTHONPATH", "")
        args_a = [sys.executable, "-m", "blindroster", "release", str(pa), "--db", str(self.db)]
        args_b = [sys.executable, "-m", "blindroster", "release", str(pb), "--db", str(self.db)]
        p_a = subprocess.Popen(args_a, cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8")
        p_b = subprocess.Popen(args_b, cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8")
        out_a, err_a = p_a.communicate(timeout=60)
        out_b, err_b = p_b.communicate(timeout=60)

        results = [(p_a.returncode, out_a, err_a), (p_b.returncode, out_b, err_b)]
        successes = [r for r in results if r[0] == 0]
        conflicts = [r for r in results if r[0] == 1 and '"revision_conflict"' in r[1]]
        self.assertEqual(len(successes), 1, results)
        self.assertEqual(len(conflicts), 1, results)
        self.assertEqual(current_revision(self.db), 1)

        import sqlite3

        conn = sqlite3.connect(self.db)
        try:
            edge_count = conn.execute("SELECT COUNT(*) FROM edges").fetchone()[0]
            batch_count = conn.execute("SELECT COUNT(*) FROM batches").fetchone()[0]
        finally:
            conn.close()
        self.assertEqual((edge_count, batch_count), (1, 1))


class ExampleRegressionTests(unittest.TestCase):
    def test_five_batch_tight_example_matches_oracle_and_review(self) -> None:
        raw = load_json_file(ROOT / "examples" / "five_batch_tight.json")
        case = parse_case(raw)
        planned = plan_case(case)
        self.assertEqual(planned["status"], "feasible")
        self.assertEqual(planned["selected_cards"], ["redundant_quota", "redundant_same"])
        review = review_plan(case, planned)
        self.assertTrue(review["ok"], review["errors"])

        for cards in ([], planned["selected_cards"]):
            for q in case.queries:
                expected = query_oracle(case, q, cards)
                actual = analyze_query(case, q, cards, witnesses=True)
                self.assertEqual({x["target"]["codename"] for x in actual["identities"]}, set(expected))
                for ident in actual["identities"]:
                    name = ident["target"]["codename"]
                    self.assertEqual(
                        tuple(ident["witness_key"]),
                        tuple(case.person_names[v] for v in expected[name]),
                    )


if __name__ == "__main__":
    unittest.main()
