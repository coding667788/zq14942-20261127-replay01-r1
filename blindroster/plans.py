from __future__ import annotations

from typing import Any, Iterable

from .analysis import analyze_query, query_meets_k
from .model import Case
from .solver import is_consistent


def card_lex_key(cid: Any) -> Any:
    return cid if isinstance(cid, str) else str(cid)


def card_lex_list(card_ids: Iterable[Any]) -> list[Any]:
    """Ascending card-ID list using dictionary order (IDs are normally strings)."""
    return sorted(card_ids, key=card_lex_key)


def selection_is_feasible(case: Case, card_ids: Iterable[Any]) -> bool:
    cards = list(card_ids)
    if not is_consistent(case, cards):
        return False
    return all(query_meets_k(case, q, cards) for q in case.queries)


def full_query_results(case: Case, card_ids: Iterable[Any]) -> list[dict[str, Any]]:
    cards = list(card_ids)
    return [analyze_query(case, q, cards, witnesses=True) for q in case.queries]


def plan_case(case: Case) -> dict[str, Any]:
    """Find the uniquely preferred feasible card set under the specified order."""
    lex_cards = sorted(case.cards, key=lambda c: card_lex_key(c.cid))
    all_ids = [c.cid for c in lex_cards]
    all_utility = sum(c.utility for c in lex_cards)
    m = len(lex_cards)

    if not selection_is_feasible(case, []):
        return {
            "schema": "blindroster-plan/1",
            "status": "infeasible",
            "selected_cards": [],
            "cards": [],
            "card_ids": [],
            "total_utility": 0,
            "card_count": 0,
            "reason": "even the empty published-card set does not satisfy all queries",
        }

    # Positive utilities make the all-card set the utility maximum whenever it works.
    if selection_is_feasible(case, all_ids):
        best_ids = all_ids
        best_util = all_utility
        evaluated = 2
        singleton_infeasible: list[Any] = []
    else:
        # A card that fails by itself can never belong to a feasible superset.
        viable_cards = []
        singleton_infeasible = []
        evaluated = 1
        for card in lex_cards:
            evaluated += 1
            if selection_is_feasible(case, [card.cid]):
                viable_cards.append(card)
            else:
                singleton_infeasible.append(card.cid)

        # High utility first tends to find the optimum incumbent early; this does
        # not change the comparator or exhaustive correctness.
        search_cards = sorted(viable_cards, key=lambda c: (-c.utility, card_lex_key(c.cid)))
        ids = [c.cid for c in search_cards]
        utils = [c.utility for c in search_cards]
        sm = len(ids)
        suffix_util = [0] * (sm + 1)
        for i in range(sm - 1, -1, -1):
            suffix_util[i] = suffix_util[i + 1] + utils[i]

        best_ids: list[Any] = []
        best_util = 0
        best_comparator: tuple[int, int, tuple[Any, ...]] | None = None

        def consider(selected: list[Any], util: int) -> None:
            nonlocal best_ids, best_util, best_comparator
            cid_list = card_lex_list(selected)
            lex_tuple = tuple(card_lex_key(x) for x in cid_list)
            comparator = (-util, len(cid_list), lex_tuple)
            if best_comparator is None or comparator < best_comparator:
                best_comparator = comparator
                best_ids = cid_list
                best_util = util

        consider([], 0)

        def dfs(i: int, selected: list[Any], util: int) -> None:
            nonlocal evaluated
            if util + suffix_util[i] < best_util:
                return
            if i == sm:
                return

            new_selected = selected + [ids[i]]
            new_util = util + utils[i]
            evaluated += 1
            if selection_is_feasible(case, new_selected):
                consider(new_selected, new_util)
                dfs(i + 1, new_selected, new_util)
            # If inclusion is infeasible, every superset is infeasible too.

            dfs(i + 1, selected, util)

        dfs(0, [], 0)

    results = full_query_results(case, best_ids)
    return {
        "schema": "blindroster-plan/1",
        "status": "feasible",
        "selected_cards": best_ids,
        "cards": best_ids,
        "card_ids": best_ids,
        "total_utility": best_util,
        "utility": best_util,
        "card_count": len(best_ids),
        "tie_break": ["max_total_utility", "min_card_count", "ascending_card_id_list_lexicographic"],
        "queries": results,
        "query_results": results,
        "search": {
            "cards": m,
            "feasibility_checks": evaluated,
            "singleton_infeasible_cards": singleton_infeasible,
        },
    }
