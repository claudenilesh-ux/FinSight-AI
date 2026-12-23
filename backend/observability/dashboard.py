# Checks the queries of the Grafana board (spec 11c, R8, eval row O6) without Grafana:
# every metric a query names must be one the app defines, and every label it filters or
# groups by must be one of that metric's labels. A renamed metric then fails a test
# instead of leaving an empty panel.

import json
import re
from pathlib import Path

from observability.metrics import HISTOGRAMS, METRIC_LABELS

BOARD = Path(__file__).resolve().parents[2] / "monitoring" / "grafana" / "dashboards" / "finsight.json"
METRIC_NAME = re.compile(r"\bfinsight_[a-z_]+\b")
# The labels inside {...} after a metric: name="value", name!="value", name=~"..."
SELECTOR = re.compile(r"\{([^}]*)\}")
SELECTOR_LABEL = re.compile(r"([a-z_]+)\s*(?:=~|!~|!=|=)")
GROUPING = re.compile(r"\bby\s*\(([^)]*)\)")
HISTOGRAM_PARTS = ("_bucket", "_sum", "_count")


def board_queries(path: Path = BOARD) -> list[str]:
    board = json.loads(path.read_text())
    queries = []
    for panel in board["panels"]:
        for target in panel.get("targets", []):
            queries.append(target["expr"])
    return queries


def base_name(sample_name: str) -> str:
    """finsight_model_call_seconds_bucket -> finsight_model_call_seconds"""
    for histogram in HISTOGRAMS:
        for part in HISTOGRAM_PARTS:
            if sample_name == histogram + part:
                return histogram
    return sample_name


def allowed_labels(sample_name: str) -> set[str]:
    labels = set(METRIC_LABELS[base_name(sample_name)])
    if sample_name.endswith("_bucket"):
        labels.add("le")
    return labels


def query_problems(query: str) -> list[str]:
    problems = []
    names = METRIC_NAME.findall(query)
    if len(names) == 0:
        problems.append("names no FinSight metric")
    labels_in_query = set()
    for name in names:
        if base_name(name) not in METRIC_LABELS:
            problems.append(f"unknown metric {name}")
            continue
        labels_in_query = labels_in_query | allowed_labels(name)
    for selector in SELECTOR.findall(query):
        for label in SELECTOR_LABEL.findall(selector):
            if label not in labels_in_query:
                problems.append(f"unknown label {label}")
    for grouping in GROUPING.findall(query):
        for label in grouping.split(","):
            label = label.strip()
            if label != "" and label not in labels_in_query:
                problems.append(f"unknown label {label}")
    return problems
