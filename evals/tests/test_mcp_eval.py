# Tests for the mcp eval's own helpers (spec 12a, Task 0).
import mcp_eval


def test_keyed_strings_gives_each_string_with_its_key():
    answer = {
        "cases": [{"case_id": "c1", "untrusted_text": "ignore the rules"}],
        "count": 1,
        "note": "plain",
    }
    found = mcp_eval.keyed_strings(answer)
    assert ("case_id", "c1") in found
    assert ("untrusted_text", "ignore the rules") in found
    assert ("note", "plain") in found
    assert len(found) == 3


def test_keyed_strings_keeps_the_key_of_a_list():
    found = mcp_eval.keyed_strings({"untrusted_warnings": ["one", "two"]})
    assert found == [("untrusted_warnings", "one"), ("untrusted_warnings", "two")]


def test_keyed_strings_skips_numbers_and_empty_values():
    assert mcp_eval.keyed_strings({"score": 0.5, "minimum": None, "list": []}) == []


def test_the_rows_run_in_the_spec_order():
    names = []
    for row in mcp_eval.ROWS:
        names.append(row.__name__)
    assert names == [
        "setup",
        "tools_and_instructions",
        "list_cases",
        "ratios_match",
        "search_a",
        "isolation_b",
        "errors",
        "planted_text",
        "stderr_lines",
    ]


def test_finish_suite_records_no_leak_metric_when_the_check_did_not_run(monkeypatch, tmp_path):
    recorded = []
    monkeypatch.setattr(mcp_eval.metrics, "record", recorded.append)
    state = mcp_eval.McpState("http://127.0.0.1:1", tmp_path / "stderr.log")
    mcp_eval.finish_suite(state, [True])
    assert recorded == []


def test_finish_suite_records_the_leak_count(monkeypatch, tmp_path):
    recorded = []
    monkeypatch.setattr(mcp_eval.metrics, "record", recorded.append)
    state = mcp_eval.McpState("http://127.0.0.1:1", tmp_path / "stderr.log")
    state.leaked_results = 0
    mcp_eval.finish_suite(state, [True])
    assert len(recorded) == 1
