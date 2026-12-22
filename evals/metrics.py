"""The scores of an eval run (spec 09a, R1 and R2).

Each suite records its metrics here, before its asserts, so a failing row still reports
its score. run.py calls clear() once at the start of a run, then reads recorded() at the
end and writes them into the results file. No database and no network here.

Three helpers build a Metric:
    share("ask", "faithfulness", 17, 17, pass_mark=1.0)    -> 1.0,    "17 of 17"
    count("ask", "leaked_citations", 0, pass_mark=0)         -> 0.0,    "0"  (lower is better)
    score("retrieval", "hybrid_mrr_at_5", 0.78123, "0.781")  -> 0.7812, "0.781"
"""

import math
import re
from dataclasses import dataclass

# Suite and metric ids: lower-case letters, digits and "_" only.
ID_PATTERN = r"[a-z0-9_]+"
MAX_DETAIL_LENGTH = 100
DECIMALS = 4


@dataclass(frozen=True)
class Metric:
    suite: str  # a suite name of run.py, such as "ask"
    metric: str  # such as "citation_accuracy"
    value: float  # finite, rounded to 4 decimals
    detail: str  # at most 100 characters, such as "13 of 17"
    pass_mark: float | None  # None when the metric has no pass mark
    higher_is_better: bool

    def __post_init__(self):
        # Every Metric is checked, however it was built.
        check_id(self.suite, "suite")
        check_id(self.metric, "metric")
        check_number(self.value, "value")
        if self.pass_mark is not None:
            check_number(self.pass_mark, "pass mark")
        if not isinstance(self.detail, str):
            raise ValueError("The detail must be text.")
        if len(self.detail) > MAX_DETAIL_LENGTH:
            raise ValueError(f"The detail is longer than {MAX_DETAIL_LENGTH} characters.")
        if not isinstance(self.higher_is_better, bool):
            raise ValueError("higher_is_better must be True or False.")


# ---------- Checks ----------


def check_id(text, what: str) -> None:
    if not isinstance(text, str):
        raise ValueError(f"The {what} id must be text.")
    if re.fullmatch(ID_PATTERN, text) is None:
        raise ValueError(f"The {what} id {text!r} may use only a-z, 0-9 and _.")


def check_number(number, what: str) -> None:
    # A bool is an int in Python, but True is not a score.
    if isinstance(number, bool):
        raise ValueError(f"The {what} must be a number, not True or False.")
    if not isinstance(number, (int, float)):
        raise ValueError(f"The {what} must be a number.")
    if not math.isfinite(number):
        raise ValueError(f"The {what} must be a finite number.")


def check_whole_number(number, what: str) -> None:
    if isinstance(number, bool) or not isinstance(number, int):
        raise ValueError(f"The {what} must be a whole number.")
    if number < 0:
        raise ValueError(f"The {what} must not be negative.")


def rounded_pass_mark(pass_mark: float | None) -> float | None:
    if pass_mark is None:
        return None
    check_number(pass_mark, "pass mark")
    return round(pass_mark, DECIMALS)


# ---------- Building metrics ----------


def share(suite, metric, part: int, whole: int, pass_mark: float | None = None) -> Metric:
    """The share of `whole` that passed, such as 13 of 17 = 0.7647. Higher is better."""
    check_whole_number(part, "part")
    check_whole_number(whole, "whole")
    if part > whole:
        raise ValueError(f"The part ({part}) is greater than the whole ({whole}).")

    # An empty score proves nothing: 0 of 0 is 0.0, never 1.0.
    if whole == 0:
        value = 0.0
    else:
        value = round(part / whole, DECIMALS)

    return Metric(
        suite=suite,
        metric=metric,
        value=value,
        detail=f"{part} of {whole}",
        pass_mark=rounded_pass_mark(pass_mark),
        higher_is_better=True,
    )


def count(
    suite,
    metric,
    number: int,
    pass_mark: float | None = None,
    higher_is_better: bool = False,
) -> Metric:
    """A count, such as leaked citations. Lower is better unless said otherwise."""
    check_whole_number(number, "count")
    return Metric(
        suite=suite,
        metric=metric,
        value=float(number),
        detail=str(number),
        pass_mark=rounded_pass_mark(pass_mark),
        higher_is_better=higher_is_better,
    )


def score(suite, metric, value: float, detail: str, pass_mark: float | None = None) -> Metric:
    """A score worked out by the suite, such as MRR@5. Higher is better."""
    check_number(value, "value")
    return Metric(
        suite=suite,
        metric=metric,
        value=round(value, DECIMALS),
        detail=detail,
        pass_mark=rounded_pass_mark(pass_mark),
        higher_is_better=True,
    )


# ---------- The list of this run's metrics ----------

recorded_metrics: list[Metric] = []


def record(metric: Metric) -> None:
    """Add a metric to this run's list. The same suite and metric twice is an error."""
    if not isinstance(metric, Metric):
        raise ValueError("record() takes a Metric.")
    for earlier in recorded_metrics:
        if earlier.suite == metric.suite and earlier.metric == metric.metric:
            raise ValueError(f"{metric.suite}/{metric.metric} was already recorded in this run.")
    recorded_metrics.append(metric)


def recorded() -> list[Metric]:
    """A copy of this run's metrics, in the order they were recorded."""
    return list(recorded_metrics)


def clear() -> None:
    """Forget every recorded metric (run.py calls this at the start of a run)."""
    recorded_metrics.clear()
