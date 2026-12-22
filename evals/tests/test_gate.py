# Tests of evals/gate.py (spec 09a, R8, R9, R10 and R19): cases G1 to G31 and G18b
# of the spec's "Evals" table. No database and no network.
#
# Every case starts from the small made-up baseline B of the spec:
#   ask/citation_accuracy      0.7647  pass mark 0.7059  higher is better
#   ask/leaked_citations       0       pass mark 0       lower is better
#   ask/rows_total             26      no pass mark      higher is better
#   retrieval/hybrid_mrr_at_5  0.7810  pass mark 0.65    higher is better
# provider mock, embedding mock-hash-v1, prompts {"explain_ratio": 1}.

import copy
import json

import gate

ALL_SUITES = [
    "correctness", "edge_cases", "end_to_end", "jobs", "explanations", "retrieval", "ask",
    "agent", "multi_agent",
]  # fmt: skip

RUN_KEYS = {
    "format", "started_at", "finished_at", "duration_seconds", "git_commit", "git_dirty",
    "provider", "llm_model", "embedding_model", "prompt_versions", "prompts_folder_default",
    "suites", "full_run", "suite_seconds", "rows_passed", "rows_total", "passed", "metrics",
}  # fmt: skip

BASELINE_KEYS = {
    "format", "git_commit", "provider", "llm_model", "embedding_model", "prompt_versions",
    "metrics", "accepted_drops",
}  # fmt: skip


# ---------- Building made-up files ----------


def metric(suite, name, value, detail, pass_mark, higher_is_better):
    return {
        "suite": suite,
        "metric": name,
        "value": value,
        "detail": detail,
        "pass_mark": pass_mark,
        "higher_is_better": higher_is_better,
    }


def b_metrics() -> list[dict]:
    return [
        metric("ask", "citation_accuracy", 0.7647, "13 of 17", 0.7059, True),
        metric("ask", "leaked_citations", 0.0, "0", 0.0, False),
        metric("ask", "rows_total", 26.0, "26", None, True),
        metric("retrieval", "hybrid_mrr_at_5", 0.781, "0.781", 0.65, True),
    ]


def make_baseline() -> dict:
    return {
        "format": 1,
        "git_commit": "b" * 40,
        "provider": "mock",
        "llm_model": "mock",
        "embedding_model": "mock-hash-v1",
        "prompt_versions": {"explain_ratio": 1},
        "metrics": b_metrics(),
        "accepted_drops": [],
    }


# A full, clean mock run with exactly B's metrics.
def make_run() -> dict:
    return {
        "format": 1,
        "started_at": "2026-12-22T10:00:00+00:00",
        "finished_at": "2026-12-22T10:10:12+00:00",
        "duration_seconds": 612.4,
        "git_commit": "a" * 40,
        "git_dirty": False,
        "provider": "mock",
        "llm_model": "mock",
        "embedding_model": "mock-hash-v1",
        "prompt_versions": {"explain_ratio": 1},
        "prompts_folder_default": True,
        "suites": list(ALL_SUITES),
        "full_run": True,
        "suite_seconds": {"ask": 100.0, "retrieval": 50.0},
        "rows_passed": 120,
        "rows_total": 120,
        "passed": True,
        "metrics": b_metrics(),
    }


# Find one metric in a run or baseline, to change it.
def find(document: dict, suite: str, name: str) -> dict:
    for item in document["metrics"]:
        if item["suite"] == suite and item["metric"] == name:
            return item
    raise AssertionError(f"{suite}/{name} is not in the test data")


def remove(document: dict, suite: str, name: str) -> None:
    kept = []
    for item in document["metrics"]:
        if item["suite"] == suite and item["metric"] == name:
            continue
        kept.append(item)
    document["metrics"] = kept


def write_json(path, document) -> str:
    # json.dumps writes NaN and Infinity as JSON text, as a broken run could.
    path.write_text(json.dumps(document))
    return str(path)


# Run the gate's command line on a run and a baseline. Returns (exit code, output).
def gate_run(tmp_path, capsys, run: dict, baseline: dict | None) -> tuple[int, str]:
    results_path = write_json(tmp_path / "results.json", run)
    baseline_path = tmp_path / "baseline.json"
    if baseline is not None:
        write_json(baseline_path, baseline)
    code = gate.main([results_path, "--baseline", str(baseline_path)])
    return code, capsys.readouterr().out


# ---------- G1 to G16: the gate ----------


def test_g1_run_equal_to_baseline_passes(tmp_path, capsys):
    code, output = gate_run(tmp_path, capsys, make_run(), make_baseline())
    assert code == 0, output
    assert "Gate: PASS (4 metrics compared)" in output
    assert "FAIL" not in output


def test_g1_header_line(tmp_path, capsys):
    code, output = gate_run(tmp_path, capsys, make_run(), make_baseline())
    header = "Eval gate: run aaaaaaa vs baseline bbbbbbb (provider mock, embedding mock-hash-v1)"
    assert header in output


def test_g1_header_unknown_commit(tmp_path, capsys):
    run = make_run()
    run["git_commit"] = None
    baseline = make_baseline()
    baseline["git_commit"] = None
    code, output = gate_run(tmp_path, capsys, run, baseline)
    assert code == 0
    assert "Eval gate: run unknown vs baseline unknown" in output


def test_g1_compare_report_fields():
    report = gate.compare(make_run(), make_baseline())
    assert report.passed is True
    assert report.problems == []
    assert report.new == []
    assert report.better == []
    assert report.prompt_changes == []
    assert report.not_compared == []
    assert report.unchanged == 4


def test_g1_values_compared_after_rounding(tmp_path, capsys):
    # 0.76474 rounds to 0.7647: the same value, not a drop.
    run = make_run()
    find(run, "ask", "citation_accuracy")["value"] = 0.76474
    code, output = gate_run(tmp_path, capsys, run, make_baseline())
    assert code == 0, output


def test_g2_drop_onto_the_pass_mark_fails(tmp_path, capsys):
    run = make_run()
    find(run, "ask", "citation_accuracy").update({"value": 0.7059, "detail": "12 of 17"})
    code, output = gate_run(tmp_path, capsys, run, make_baseline())
    assert code == 1, output
    assert "FAIL  ask/citation_accuracy: 0.7647 -> 0.7059 (allowed: >= 0.7647)" in output
    # Exactly on the pass mark passes the pass mark: no pass-mark line.
    assert "below its pass mark" not in output
    assert "Gate: FAIL (1 problem" in output


def test_g3_drop_below_the_pass_mark_gives_two_lines(tmp_path, capsys):
    run = make_run()
    find(run, "ask", "citation_accuracy").update({"value": 0.6471, "detail": "11 of 17"})
    code, output = gate_run(tmp_path, capsys, run, make_baseline())
    assert code == 1, output
    assert "FAIL  ask/citation_accuracy: 0.7647 -> 0.6471 (allowed: >= 0.7647)" in output
    assert "FAIL  ask/citation_accuracy: 0.6471 is below its pass mark 0.7059" in output
    assert "Gate: FAIL (2 problems)" in output


def test_g3_compare_report_fields():
    run = make_run()
    find(run, "ask", "citation_accuracy")["value"] = 0.6471
    report = gate.compare(run, make_baseline())
    assert report.passed is False
    assert len(report.problems) == 2


def test_g4_lower_is_better_rise_fails(tmp_path, capsys):
    run = make_run()
    find(run, "ask", "leaked_citations").update({"value": 1.0, "detail": "1"})
    code, output = gate_run(tmp_path, capsys, run, make_baseline())
    assert code == 1, output
    assert "FAIL  ask/leaked_citations: 0.0000 -> 1.0000 (allowed: <= 0.0000)" in output
    assert "FAIL  ask/leaked_citations: 1.0000 is above its pass mark 0.0000" in output
    assert "Gate: FAIL (2 problems)" in output


def test_g4_lower_is_better_fall_is_better(tmp_path, capsys):
    # A lower count is better for a lower-is-better metric.
    run = make_run()
    baseline = make_baseline()
    find(baseline, "ask", "leaked_citations").update({"value": 2.0, "pass_mark": 3.0})
    find(run, "ask", "leaked_citations").update({"value": 1.0, "pass_mark": 3.0})
    code, output = gate_run(tmp_path, capsys, run, baseline)
    assert code == 0, output
    assert "better ask/leaked_citations: 2.0000 -> 1.0000" in output


def test_g5_metric_missing_from_full_run_fails(tmp_path, capsys):
    run = make_run()
    remove(run, "retrieval", "hybrid_mrr_at_5")
    code, output = gate_run(tmp_path, capsys, run, make_baseline())
    assert code == 1, output
    assert "FAIL  retrieval/hybrid_mrr_at_5: missing from this run" in output


def test_g5_baseline_suite_missing_from_full_run_fails(tmp_path, capsys):
    # A full run that lacks a whole baseline suite: its metrics are missing, not "not compared".
    run = make_run()
    run["suites"].remove("retrieval")
    remove(run, "retrieval", "hybrid_mrr_at_5")
    code, output = gate_run(tmp_path, capsys, run, make_baseline())
    assert code == 1, output
    assert "FAIL  retrieval/hybrid_mrr_at_5: missing from this run" in output
    assert "not compared" not in output


def test_g6_new_metric_is_reported_not_failed(tmp_path, capsys):
    run = make_run()
    run["metrics"].append(metric("ask", "new_score", 0.5, "1 of 2", None, True))
    code, output = gate_run(tmp_path, capsys, run, make_baseline())
    assert code == 0, output
    assert "new   ask/new_score: 0.5000 (not gated yet; add it with --update-baseline)" in output
    report = gate.compare(run, make_baseline())
    assert len(report.new) == 1


def test_g7_better_metric_is_reported_not_failed(tmp_path, capsys):
    run = make_run()
    find(run, "retrieval", "hybrid_mrr_at_5").update({"value": 0.8, "detail": "0.800"})
    code, output = gate_run(tmp_path, capsys, run, make_baseline())
    assert code == 0, output
    expected = "better retrieval/hybrid_mrr_at_5: 0.7810 -> 0.8000 (update the baseline with --update-baseline)"
    assert expected in output
    assert "Gate: PASS (4 metrics compared)" in output
    report = gate.compare(run, make_baseline())
    assert len(report.better) == 1
    assert report.unchanged == 3


def test_g8_row_removed_fails(tmp_path, capsys):
    run = make_run()
    find(run, "ask", "rows_total").update({"value": 25.0, "detail": "25"})
    code, output = gate_run(tmp_path, capsys, run, make_baseline())
    assert code == 1, output
    assert "FAIL  ask/rows_total: 26.0000 -> 25.0000 (allowed: >= 26.0000)" in output


def test_g9_named_suites_compare_only_their_own(tmp_path, capsys):
    run = make_run()
    run["suites"] = ["ask"]
    run["full_run"] = False
    remove(run, "retrieval", "hybrid_mrr_at_5")
    code, output = gate_run(tmp_path, capsys, run, make_baseline())
    assert code == 0, output
    assert "not compared: retrieval (this run did not include them)" in output
    assert "missing from this run" not in output
    assert "Gate: PASS (3 metrics compared)" in output
    report = gate.compare(run, make_baseline())
    assert report.not_compared == ["retrieval"]


def test_g10_weakened_pass_mark_fails(tmp_path, capsys):
    run = make_run()
    find(run, "ask", "citation_accuracy")["pass_mark"] = 0.6
    code, output = gate_run(tmp_path, capsys, run, make_baseline())
    assert code == 1, output
    assert "FAIL  ask/citation_accuracy: pass mark weakened 0.7059 -> 0.6000" in output


def test_g10_pass_mark_to_null_counts_as_weakened(tmp_path, capsys):
    run = make_run()
    find(run, "ask", "citation_accuracy")["pass_mark"] = None
    code, output = gate_run(tmp_path, capsys, run, make_baseline())
    assert code == 1, output
    assert "FAIL  ask/citation_accuracy: pass mark weakened 0.7059 -> " in output


def test_g10_lower_is_better_pass_mark_raised_is_weakened(tmp_path, capsys):
    run = make_run()
    find(run, "ask", "leaked_citations")["pass_mark"] = 1.0
    code, output = gate_run(tmp_path, capsys, run, make_baseline())
    assert code == 1, output
    assert "FAIL  ask/leaked_citations: pass mark weakened 0.0000 -> 1.0000" in output


def test_g10_stricter_pass_mark_is_allowed(tmp_path, capsys):
    run = make_run()
    find(run, "ask", "citation_accuracy")["pass_mark"] = 0.75
    code, output = gate_run(tmp_path, capsys, run, make_baseline())
    assert code == 0, output


def test_g11_direction_changed_fails(tmp_path, capsys):
    run = make_run()
    find(run, "ask", "leaked_citations")["higher_is_better"] = True
    code, output = gate_run(tmp_path, capsys, run, make_baseline())
    assert code == 1, output
    assert "FAIL  ask/leaked_citations: direction changed" in output


def test_g12_ollama_run_is_not_comparable(tmp_path, capsys):
    run = make_run()
    run["provider"] = "ollama"
    code, output = gate_run(tmp_path, capsys, run, make_baseline())
    assert code == 2, output


def test_g12_other_embedding_model_is_not_comparable(tmp_path, capsys):
    run = make_run()
    run["embedding_model"] = "nomic-embed-text"
    code, output = gate_run(tmp_path, capsys, run, make_baseline())
    assert code == 2, output


def test_g13_nan_value_is_refused(tmp_path, capsys):
    run = make_run()
    find(run, "ask", "citation_accuracy")["value"] = float("nan")
    code, output = gate_run(tmp_path, capsys, run, make_baseline())
    assert code == 2, output


def test_g13_infinity_value_is_refused(tmp_path, capsys):
    run = make_run()
    find(run, "ask", "citation_accuracy")["value"] = float("inf")
    code, output = gate_run(tmp_path, capsys, run, make_baseline())
    assert code == 2, output


def test_g13_nan_in_baseline_is_refused(tmp_path, capsys):
    baseline = make_baseline()
    find(baseline, "ask", "citation_accuracy")["value"] = float("nan")
    code, output = gate_run(tmp_path, capsys, make_run(), baseline)
    assert code == 2, output


def test_g13_string_value_is_refused(tmp_path, capsys):
    run = make_run()
    find(run, "ask", "citation_accuracy")["value"] = "0.7647"
    code, output = gate_run(tmp_path, capsys, run, make_baseline())
    assert code == 2, output


def test_g13_bool_value_is_refused(tmp_path, capsys):
    run = make_run()
    find(run, "ask", "leaked_citations")["value"] = False
    code, output = gate_run(tmp_path, capsys, run, make_baseline())
    assert code == 2, output


def test_g14_duplicate_metric_in_run_is_refused(tmp_path, capsys):
    run = make_run()
    run["metrics"].append(copy.deepcopy(find(run, "ask", "citation_accuracy")))
    code, output = gate_run(tmp_path, capsys, run, make_baseline())
    assert code == 2, output


def test_g14_duplicate_metric_in_baseline_is_refused(tmp_path, capsys):
    baseline = make_baseline()
    baseline["metrics"].append(copy.deepcopy(find(baseline, "ask", "citation_accuracy")))
    code, output = gate_run(tmp_path, capsys, make_run(), baseline)
    assert code == 2, output


def test_g15_missing_baseline_file_is_refused(tmp_path, capsys):
    code, output = gate_run(tmp_path, capsys, make_run(), None)
    assert code == 2, output


def test_g15_baseline_without_metrics_is_refused(tmp_path, capsys):
    baseline = make_baseline()
    baseline["metrics"] = []
    code, output = gate_run(tmp_path, capsys, make_run(), baseline)
    assert code == 2, output


def test_g15_unknown_key_in_a_metric_is_refused(tmp_path, capsys):
    run = make_run()
    find(run, "ask", "citation_accuracy")["note"] = "extra"
    code, output = gate_run(tmp_path, capsys, run, make_baseline())
    assert code == 2, output


def test_g15_unknown_key_in_the_results_file_is_refused(tmp_path, capsys):
    run = make_run()
    run["extra"] = 1
    code, output = gate_run(tmp_path, capsys, run, make_baseline())
    assert code == 2, output
    assert "extra" in output


def test_g15_missing_key_in_the_results_file_is_refused(tmp_path, capsys):
    run = make_run()
    del run["provider"]
    code, output = gate_run(tmp_path, capsys, run, make_baseline())
    assert code == 2, output
    assert "provider" in output


def test_g15_unknown_key_in_the_baseline_is_refused(tmp_path, capsys):
    baseline = make_baseline()
    baseline["extra"] = 1
    code, output = gate_run(tmp_path, capsys, make_run(), baseline)
    assert code == 2, output


def test_g15_wrong_format_is_refused(tmp_path, capsys):
    run = make_run()
    run["format"] = 2
    code, output = gate_run(tmp_path, capsys, run, make_baseline())
    assert code == 2, output


def test_g15_results_file_not_json_is_refused(tmp_path, capsys):
    results_path = tmp_path / "results.json"
    results_path.write_text("this is not JSON")
    baseline_path = write_json(tmp_path / "baseline.json", make_baseline())
    code = gate.main([str(results_path), "--baseline", baseline_path])
    output = capsys.readouterr().out
    assert code == 2, output


def test_g15_results_file_missing_is_refused(tmp_path, capsys):
    baseline_path = write_json(tmp_path / "baseline.json", make_baseline())
    code = gate.main([str(tmp_path / "no-such-file.json"), "--baseline", baseline_path])
    assert code == 2


def test_g15_read_json_raises_gate_error(tmp_path):
    path = tmp_path / "broken.json"
    path.write_text("{")
    try:
        gate.read_json(path, "results")
    except gate.GateError:
        return
    raise AssertionError("read_json did not raise GateError for a broken file")


def test_g16_prompt_change_is_printed_not_failed(tmp_path, capsys):
    run = make_run()
    run["prompt_versions"] = {"explain_ratio": 2}
    code, output = gate_run(tmp_path, capsys, run, make_baseline())
    assert code == 0, output
    assert "prompt changed: explain_ratio v1 -> v2" in output
    report = gate.compare(run, make_baseline())
    assert len(report.prompt_changes) == 1


def test_g16_prompt_change_with_a_drop_fails_on_the_score(tmp_path, capsys):
    run = make_run()
    run["prompt_versions"] = {"explain_ratio": 900}
    find(run, "ask", "citation_accuracy")["value"] = 0.7059
    code, output = gate_run(tmp_path, capsys, run, make_baseline())
    assert code == 1, output
    assert "prompt changed: explain_ratio v1 -> v900" in output


# ---------- G17 to G22 and G18b: --update-baseline ----------


def update_baseline(tmp_path, capsys, run: dict, baseline: dict | None, allow_drop=False):
    results_path = write_json(tmp_path / "results.json", run)
    baseline_path = tmp_path / "baseline.json"
    if baseline is not None:
        write_json(baseline_path, baseline)
    arguments = ["--update-baseline", results_path, "--baseline", str(baseline_path)]
    if allow_drop:
        arguments.append("--allow-drop")
    code = gate.main(arguments)
    return code, capsys.readouterr().out, baseline_path


# The order of metrics in a baseline file: by suite, then by metric.
def suite_then_metric(item: dict) -> tuple[str, str]:
    return (item["suite"], item["metric"])


# The exact text --update-baseline must write for a run (R10).
def expected_baseline_text(run: dict, accepted_drops: list) -> str:
    document = {
        "format": 1,
        "git_commit": run["git_commit"],
        "provider": run["provider"],
        "llm_model": run["llm_model"],
        "embedding_model": run["embedding_model"],
        "prompt_versions": run["prompt_versions"],
        "metrics": sorted(run["metrics"], key=suite_then_metric),
        "accepted_drops": accepted_drops,
    }
    return json.dumps(document, indent=2, sort_keys=True) + "\n"


def test_g17_full_clean_run_is_written(tmp_path, capsys):
    run = make_run()
    # Unsorted on purpose: the file must sort them by suite, then metric.
    run["metrics"].reverse()
    run["metrics"].append(metric("agent", "claims_cited", 1.0, "4 of 4", 1.0, True))
    code, output, baseline_path = update_baseline(tmp_path, capsys, run, make_baseline())
    assert code == 0, output
    text = baseline_path.read_text()
    assert text == expected_baseline_text(run, [])
    written = json.loads(text)
    assert set(written) == BASELINE_KEYS
    assert written["accepted_drops"] == []
    assert written["metrics"][0]["suite"] == "agent"


def test_g18_run_with_a_failed_row_is_refused(tmp_path, capsys):
    run = make_run()
    run["passed"] = False
    run["rows_passed"] = 119
    before = json.dumps(make_baseline())
    code, output, baseline_path = update_baseline(tmp_path, capsys, run, make_baseline())
    assert code == 2, output
    assert baseline_path.read_text() == before


def test_g18b_run_with_another_prompts_folder_is_refused(tmp_path, capsys):
    run = make_run()
    run["prompts_folder_default"] = False
    before = json.dumps(make_baseline())
    code, output, baseline_path = update_baseline(tmp_path, capsys, run, make_baseline())
    assert code == 2, output
    assert baseline_path.read_text() == before


def test_g19_named_suite_run_is_refused(tmp_path, capsys):
    run = make_run()
    run["suites"] = ["ask"]
    run["full_run"] = False
    before = json.dumps(make_baseline())
    code, output, baseline_path = update_baseline(tmp_path, capsys, run, make_baseline())
    assert code == 2, output
    assert baseline_path.read_text() == before


def test_g20_ollama_run_is_refused(tmp_path, capsys):
    run = make_run()
    run["provider"] = "ollama"
    before = json.dumps(make_baseline())
    code, output, baseline_path = update_baseline(tmp_path, capsys, run, make_baseline())
    assert code == 2, output
    assert baseline_path.read_text() == before


def test_g20_run_with_the_ollama_embedding_is_refused(tmp_path, capsys):
    # PR 14 review: a mock run with --embedding ollama is not comparable with CI's runs.
    run = make_run()
    run["embedding_model"] = "nomic-embed-text"
    before = json.dumps(make_baseline())
    code, output, baseline_path = update_baseline(tmp_path, capsys, run, make_baseline())
    assert code == 2, output
    assert "embedding" in output
    assert baseline_path.read_text() == before


def test_g21_lower_metric_without_allow_drop_is_refused(tmp_path, capsys):
    run = make_run()
    find(run, "ask", "citation_accuracy").update({"value": 0.7059, "detail": "12 of 17"})
    before = json.dumps(make_baseline())
    code, output, baseline_path = update_baseline(tmp_path, capsys, run, make_baseline())
    assert code == 2, output
    assert baseline_path.read_text() == before


def test_g21_lower_metric_with_allow_drop_is_written_and_named(tmp_path, capsys):
    run = make_run()
    find(run, "ask", "citation_accuracy").update({"value": 0.7059, "detail": "12 of 17"})
    code, output, baseline_path = update_baseline(
        tmp_path, capsys, run, make_baseline(), allow_drop=True
    )
    assert code == 0, output
    drops = [
        {"suite": "ask", "metric": "citation_accuracy", "kind": "value", "from": 0.7647, "to": 0.7059}
    ]
    assert baseline_path.read_text() == expected_baseline_text(run, drops)


def test_g21_weakened_pass_mark_without_allow_drop_is_refused(tmp_path, capsys):
    run = make_run()
    find(run, "ask", "citation_accuracy")["pass_mark"] = 0.6
    before = json.dumps(make_baseline())
    code, output, baseline_path = update_baseline(tmp_path, capsys, run, make_baseline())
    assert code == 2, output
    assert baseline_path.read_text() == before


def test_g21_weakened_pass_mark_with_allow_drop_is_named(tmp_path, capsys):
    run = make_run()
    find(run, "ask", "citation_accuracy")["pass_mark"] = 0.6
    code, output, baseline_path = update_baseline(
        tmp_path, capsys, run, make_baseline(), allow_drop=True
    )
    assert code == 0, output
    written = json.loads(baseline_path.read_text())
    expected = {"suite": "ask", "metric": "citation_accuracy", "kind": "pass_mark", "from": 0.7059, "to": 0.6}
    assert written["accepted_drops"] == [expected]


def test_g21_pass_mark_to_null_with_allow_drop_has_to_null(tmp_path, capsys):
    run = make_run()
    find(run, "ask", "citation_accuracy")["pass_mark"] = None
    code, output, baseline_path = update_baseline(
        tmp_path, capsys, run, make_baseline(), allow_drop=True
    )
    assert code == 0, output
    written = json.loads(baseline_path.read_text())
    expected = {"suite": "ask", "metric": "citation_accuracy", "kind": "pass_mark", "from": 0.7059, "to": None}
    assert written["accepted_drops"] == [expected]


def test_g21_dropped_metric_without_allow_drop_is_refused(tmp_path, capsys):
    run = make_run()
    remove(run, "retrieval", "hybrid_mrr_at_5")
    before = json.dumps(make_baseline())
    code, output, baseline_path = update_baseline(tmp_path, capsys, run, make_baseline())
    assert code == 2, output
    assert baseline_path.read_text() == before


def test_g21_dropped_metric_with_allow_drop_is_named(tmp_path, capsys):
    run = make_run()
    remove(run, "retrieval", "hybrid_mrr_at_5")
    code, output, baseline_path = update_baseline(
        tmp_path, capsys, run, make_baseline(), allow_drop=True
    )
    assert code == 0, output
    written = json.loads(baseline_path.read_text())
    expected = {"suite": "retrieval", "metric": "hybrid_mrr_at_5", "kind": "removed", "from": 0.781, "to": None}
    assert written["accepted_drops"] == [expected]


def test_g21_better_metric_is_written_without_allow_drop(tmp_path, capsys):
    run = make_run()
    find(run, "retrieval", "hybrid_mrr_at_5")["value"] = 0.8
    code, output, baseline_path = update_baseline(tmp_path, capsys, run, make_baseline())
    assert code == 0, output
    assert baseline_path.read_text() == expected_baseline_text(run, [])


def test_g22_first_baseline_is_written_when_none_exists(tmp_path, capsys):
    run = make_run()
    code, output, baseline_path = update_baseline(tmp_path, capsys, run, None)
    assert code == 0, output
    assert baseline_path.read_text() == expected_baseline_text(run, [])


def test_g22_invalid_baseline_file_is_refused_and_unchanged(tmp_path, capsys):
    baseline_path = tmp_path / "baseline.json"
    baseline_path.write_text("not JSON at all")
    results_path = write_json(tmp_path / "results.json", make_run())
    code = gate.main(["--update-baseline", results_path, "--baseline", str(baseline_path)])
    assert code == 2
    assert baseline_path.read_text() == "not JSON at all"


def test_g22_plain_gate_without_baseline_file_is_refused(tmp_path, capsys):
    code, output = gate_run(tmp_path, capsys, make_run(), None)
    assert code == 2, output
    assert not (tmp_path / "baseline.json").exists()


# ---------- G23 to G27: --check-baseline-change (R19) ----------


def check_change(tmp_path, capsys, old: dict | None, new: dict) -> tuple[int, str]:
    old_path = tmp_path / "old-baseline.json"
    if old is None:
        # main has no baseline yet: CI writes an empty file.
        old_path.write_text("")
    else:
        write_json(old_path, old)
    new_path = write_json(tmp_path / "new-baseline.json", new)
    code = gate.main(["--check-baseline-change", str(old_path), new_path])
    return code, capsys.readouterr().out


def test_g23_same_baseline_passes(tmp_path, capsys):
    code, output = check_change(tmp_path, capsys, make_baseline(), make_baseline())
    assert code == 0, output
    assert "Baseline change: PASS" in output
    assert gate.check_baseline_change(make_baseline(), make_baseline()) == []


def test_g23_raised_value_passes(tmp_path, capsys):
    new = make_baseline()
    find(new, "retrieval", "hybrid_mrr_at_5")["value"] = 0.8
    code, output = check_change(tmp_path, capsys, make_baseline(), new)
    assert code == 0, output


def test_g24_lowered_value_without_entry_fails(tmp_path, capsys):
    new = make_baseline()
    find(new, "ask", "citation_accuracy").update({"value": 0.7059, "detail": "12 of 17"})
    code, output = check_change(tmp_path, capsys, make_baseline(), new)
    assert code == 1, output
    expected = "FAIL  ask/citation_accuracy: baseline value lowered 0.7647 -> 0.7059 without an accepted_drops entry"
    assert expected in output
    assert "Baseline change: FAIL (1 problem" in output
    problems = gate.check_baseline_change(make_baseline(), new)
    assert len(problems) == 1
    assert "ask/citation_accuracy: baseline value lowered 0.7647 -> 0.7059" in problems[0]


def test_g25_lowered_value_with_matching_entry_passes(tmp_path, capsys):
    new = make_baseline()
    find(new, "ask", "citation_accuracy").update({"value": 0.7059, "detail": "12 of 17"})
    new["accepted_drops"] = [
        {"suite": "ask", "metric": "citation_accuracy", "kind": "value", "from": 0.7647, "to": 0.7059}
    ]
    code, output = check_change(tmp_path, capsys, make_baseline(), new)
    assert code == 0, output
    assert "Baseline change: PASS" in output


def test_g25_entry_with_wrong_from_fails(tmp_path, capsys):
    new = make_baseline()
    find(new, "ask", "citation_accuracy").update({"value": 0.7059, "detail": "12 of 17"})
    new["accepted_drops"] = [
        {"suite": "ask", "metric": "citation_accuracy", "kind": "value", "from": 0.8, "to": 0.7059}
    ]
    code, output = check_change(tmp_path, capsys, make_baseline(), new)
    assert code == 1, output


def test_g25_entry_with_wrong_kind_fails(tmp_path, capsys):
    new = make_baseline()
    find(new, "ask", "citation_accuracy").update({"value": 0.7059, "detail": "12 of 17"})
    new["accepted_drops"] = [
        {"suite": "ask", "metric": "citation_accuracy", "kind": "pass_mark", "from": 0.7647, "to": 0.7059}
    ]
    code, output = check_change(tmp_path, capsys, make_baseline(), new)
    assert code == 1, output


def test_g26_removed_metric_fails(tmp_path, capsys):
    new = make_baseline()
    remove(new, "retrieval", "hybrid_mrr_at_5")
    code, output = check_change(tmp_path, capsys, make_baseline(), new)
    assert code == 1, output
    assert "FAIL  retrieval/hybrid_mrr_at_5: baseline removed lowered 0.7810 -> missing" in output


def test_g26_removed_metric_with_entry_passes(tmp_path, capsys):
    new = make_baseline()
    remove(new, "retrieval", "hybrid_mrr_at_5")
    new["accepted_drops"] = [
        {"suite": "retrieval", "metric": "hybrid_mrr_at_5", "kind": "removed", "from": 0.781, "to": None}
    ]
    code, output = check_change(tmp_path, capsys, make_baseline(), new)
    assert code == 0, output


def test_g26_weaker_lower_is_better_pass_mark_fails(tmp_path, capsys):
    new = make_baseline()
    find(new, "ask", "leaked_citations")["pass_mark"] = 1.0
    code, output = check_change(tmp_path, capsys, make_baseline(), new)
    assert code == 1, output
    expected = "FAIL  ask/leaked_citations: baseline pass_mark lowered 0.0000 -> 1.0000 without an accepted_drops entry"
    assert expected in output


def test_g26_pass_mark_to_null_fails(tmp_path, capsys):
    new = make_baseline()
    find(new, "ask", "citation_accuracy")["pass_mark"] = None
    code, output = check_change(tmp_path, capsys, make_baseline(), new)
    assert code == 1, output
    assert "FAIL  ask/citation_accuracy: baseline pass_mark lowered 0.7059 -> " in output


def test_g26_pass_mark_to_null_with_entry_passes(tmp_path, capsys):
    new = make_baseline()
    find(new, "ask", "citation_accuracy")["pass_mark"] = None
    new["accepted_drops"] = [
        {"suite": "ask", "metric": "citation_accuracy", "kind": "pass_mark", "from": 0.7059, "to": None}
    ]
    code, output = check_change(tmp_path, capsys, make_baseline(), new)
    assert code == 0, output


def test_g26_worse_lower_is_better_value_fails(tmp_path, capsys):
    new = make_baseline()
    find(new, "ask", "leaked_citations")["value"] = 1.0
    code, output = check_change(tmp_path, capsys, make_baseline(), new)
    assert code == 1, output
    expected = "FAIL  ask/leaked_citations: baseline value lowered 0.0000 -> 1.0000 without an accepted_drops entry"
    assert expected in output


def test_g27_no_baseline_on_main_passes(tmp_path, capsys):
    code, output = check_change(tmp_path, capsys, None, make_baseline())
    assert code == 0, output
    assert "No baseline on main yet; nothing to compare." in output
    assert gate.check_baseline_change(None, make_baseline()) == []


def test_g27_old_file_not_json_is_refused(tmp_path, capsys):
    old_path = tmp_path / "old-baseline.json"
    old_path.write_text("not JSON")
    new_path = write_json(tmp_path / "new-baseline.json", make_baseline())
    code = gate.main(["--check-baseline-change", str(old_path), new_path])
    assert code == 2


def test_g27_new_file_not_json_is_refused(tmp_path, capsys):
    old_path = write_json(tmp_path / "old-baseline.json", make_baseline())
    new_path = tmp_path / "new-baseline.json"
    new_path.write_text("not JSON")
    code = gate.main(["--check-baseline-change", old_path, str(new_path)])
    assert code == 2


# ---------- G28 to G31: a changed direction (build verifier finding F1) ----------
# A direction flipped in baseline.json lets a worse value look better, so it counts as
# a lowering of kind "direction" (from and to are true or false), which needs an
# accepted_drops entry, like a lowered value.


def flip_leaked_citations(document: dict) -> None:
    # The verifier's case: a lower-is-better count turned into higher-is-better.
    find(document, "ask", "leaked_citations").update({"higher_is_better": True, "pass_mark": 0.0})


def direction_entry() -> dict:
    return {"suite": "ask", "metric": "leaked_citations", "kind": "direction", "from": False, "to": True}


def test_g28_flipped_direction_without_entry_fails(tmp_path, capsys):
    new = make_baseline()
    flip_leaked_citations(new)
    code, output = check_change(tmp_path, capsys, make_baseline(), new)
    assert code == 1, output
    expected = (
        "FAIL  ask/leaked_citations: baseline direction changed "
        "higher_is_better false -> true without an accepted_drops entry"
    )
    assert expected in output
    assert len(gate.check_baseline_change(make_baseline(), new)) == 1


def test_g28_flipped_direction_with_a_higher_value_fails(tmp_path, capsys):
    # Leaked citations 0 -> 3 looks "better" under the new direction; still a change.
    new = make_baseline()
    flip_leaked_citations(new)
    find(new, "ask", "leaked_citations")["value"] = 3.0
    code, output = check_change(tmp_path, capsys, make_baseline(), new)
    assert code == 1, output
    assert "ask/leaked_citations: baseline direction changed" in output


def test_g28_higher_to_lower_is_better_fails(tmp_path, capsys):
    new = make_baseline()
    find(new, "ask", "citation_accuracy")["higher_is_better"] = False
    code, output = check_change(tmp_path, capsys, make_baseline(), new)
    assert code == 1, output
    assert "ask/citation_accuracy: baseline direction changed higher_is_better true -> false" in output


def test_g29_flipped_direction_with_matching_entry_passes(tmp_path, capsys):
    new = make_baseline()
    flip_leaked_citations(new)
    new["accepted_drops"] = [direction_entry()]
    code, output = check_change(tmp_path, capsys, make_baseline(), new)
    assert code == 0, output
    assert "Baseline change: PASS" in output


def test_g29_direction_entry_the_wrong_way_round_fails(tmp_path, capsys):
    new = make_baseline()
    flip_leaked_citations(new)
    entry = direction_entry()
    entry["from"] = True
    entry["to"] = False
    new["accepted_drops"] = [entry]
    code, output = check_change(tmp_path, capsys, make_baseline(), new)
    assert code == 1, output


def test_g29_value_entry_does_not_cover_a_direction_change(tmp_path, capsys):
    new = make_baseline()
    flip_leaked_citations(new)
    new["accepted_drops"] = [
        {"suite": "ask", "metric": "leaked_citations", "kind": "value", "from": 0.0, "to": 0.0}
    ]
    code, output = check_change(tmp_path, capsys, make_baseline(), new)
    assert code == 1, output


def test_g29_unchanged_direction_needs_no_entry(tmp_path, capsys):
    # A direction entry for a metric that did not change is harmless.
    new = make_baseline()
    new["accepted_drops"] = [direction_entry()]
    code, output = check_change(tmp_path, capsys, make_baseline(), new)
    assert code == 0, output


def test_g30_update_with_flipped_direction_is_refused(tmp_path, capsys):
    run = make_run()
    flip_leaked_citations(run)
    before = json.dumps(make_baseline())
    code, output, baseline_path = update_baseline(tmp_path, capsys, run, make_baseline())
    assert code == 2, output
    assert baseline_path.read_text() == before
    assert "ask/leaked_citations: baseline direction changed higher_is_better false -> true" in output


def test_g30_update_with_flipped_direction_and_allow_drop_is_named(tmp_path, capsys):
    run = make_run()
    flip_leaked_citations(run)
    code, output, baseline_path = update_baseline(
        tmp_path, capsys, run, make_baseline(), allow_drop=True
    )
    assert code == 0, output
    assert baseline_path.read_text() == expected_baseline_text(run, [direction_entry()])


def test_g30_written_baseline_passes_the_change_check(tmp_path, capsys):
    run = make_run()
    flip_leaked_citations(run)
    update_baseline(tmp_path, capsys, run, make_baseline(), allow_drop=True)
    new = json.loads((tmp_path / "baseline.json").read_text())
    assert gate.check_baseline_change(make_baseline(), new) == []


def test_g30_gate_still_fails_a_run_with_another_direction(tmp_path, capsys):
    # The baseline accepts the change, but a run must still match the baseline's direction.
    baseline = make_baseline()
    flip_leaked_citations(baseline)
    baseline["accepted_drops"] = [direction_entry()]
    code, output = gate_run(tmp_path, capsys, make_run(), baseline)
    assert code == 1, output
    assert "FAIL  ask/leaked_citations: direction changed" in output


def test_g31_direction_entry_with_numbers_is_refused(tmp_path, capsys):
    new = make_baseline()
    entry = direction_entry()
    entry["from"] = 0.0
    entry["to"] = 1.0
    new["accepted_drops"] = [entry]
    code, output = check_change(tmp_path, capsys, make_baseline(), new)
    assert code == 2, output


def test_g31_direction_entry_with_null_is_refused(tmp_path, capsys):
    new = make_baseline()
    entry = direction_entry()
    entry["to"] = None
    new["accepted_drops"] = [entry]
    code, output = check_change(tmp_path, capsys, make_baseline(), new)
    assert code == 2, output


def test_g31_value_entry_with_true_or_false_is_refused(tmp_path, capsys):
    new = make_baseline()
    new["accepted_drops"] = [
        {"suite": "ask", "metric": "leaked_citations", "kind": "value", "from": False, "to": True}
    ]
    code, output = check_change(tmp_path, capsys, make_baseline(), new)
    assert code == 2, output


# ---------- The made-up data itself ----------


def test_made_up_files_have_exactly_the_contract_keys():
    # If this fails, the test data is wrong, not the gate.
    assert set(make_run()) == RUN_KEYS
    assert set(make_baseline()) == BASELINE_KEYS
