"""Retrieval metrics: how good is a ranked list of results (spec 05, Evals, Metrics).

Pure Python. `ranked_ids` is the search's result list, best first.
`relevant_ids` is the set of ids a person marked as correct answers.
"""


# How many of the first k results are relevant, divided by k.
# Always divided by k, even when there are fewer than k results.
def precision_at_k(ranked_ids: list, relevant_ids: set, k: int) -> float:
    relevant_count = 0
    for result_id in ranked_ids[:k]:
        if result_id in relevant_ids:
            relevant_count = relevant_count + 1
    return relevant_count / k


# How many of the relevant ids appear in the first k results,
# divided by the number of relevant ids. Each relevant id counts once.
def recall_at_k(ranked_ids: list, relevant_ids: set, k: int) -> float:
    if len(relevant_ids) == 0:
        return 0.0
    found = set()
    for result_id in ranked_ids[:k]:
        if result_id in relevant_ids:
            found.add(result_id)
    return len(found) / len(relevant_ids)


# 1 divided by the rank of the first relevant result in the first k, or 0 if none.
def reciprocal_rank(ranked_ids: list, relevant_ids: set, k: int) -> float:
    rank = 1
    for result_id in ranked_ids[:k]:
        if result_id in relevant_ids:
            return 1 / rank
        rank = rank + 1
    return 0.0


# The average of a list of scores, or 0 for an empty list.
def mean(values: list[float]) -> float:
    if len(values) == 0:
        return 0.0
    return sum(values) / len(values)
