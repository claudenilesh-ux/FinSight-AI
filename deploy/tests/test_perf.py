# Tests for deploy/perf.py's own helpers (spec 12c, R6, R7, R11). They need no app.
import pytest

import perf


def values(count: int) -> list[float]:
    found = []
    for number in range(1, count + 1):
        found.append(float(number))
    return found


@pytest.mark.parametrize(
    "count, p50, p95",
    [(1, 1, 1), (2, 1, 2), (10, 5, 10), (101, 51, 96)],
)
def test_nearest_rank_percentiles(count, p50, p95):
    assert perf.percentile(values(count), 50) == p50
    assert perf.percentile(values(count), 95) == p95


def test_the_values_are_sorted_first():
    assert perf.percentile([30.0, 10.0, 20.0], 50) == 20.0


def test_an_empty_list_has_no_percentile():
    assert perf.percentile([], 95) is None


def test_the_report_line_names_the_numbers():
    result = perf.ScenarioResult("read")
    result.times_ms = [10.0, 20.0, 30.0]
    result.errors = 1
    result.seconds = 2.0
    line = perf.report_line(result)
    assert "read" in line
    assert "count 4" in line
    assert "errors 1" in line
    assert "p50 20 ms" in line
    assert "p95 30 ms" in line
    assert "max 30 ms" in line
    assert "2.0 req/s" in line


def test_an_empty_report_line_shows_dashes():
    result = perf.ScenarioResult("search")
    result.errors = 3
    result.seconds = 1.0
    line = perf.report_line(result)
    assert "p95 - ms" in line


def test_a_p95_on_the_limit_is_within_budget():
    assert perf.within_budget(1500.0, 0, 1500) is True


def test_a_p95_one_ms_over_is_not():
    assert perf.within_budget(1501.0, 0, 1500) is False


def test_any_error_breaks_the_budget():
    assert perf.within_budget(10.0, 1, 1500) is False


def test_no_percentile_breaks_the_budget():
    assert perf.within_budget(None, 0, 1500) is False


def test_the_developers_own_project_is_refused():
    with pytest.raises(SystemExit) as stopped:
        perf.read_options(["--project", "finsight"])
    assert stopped.value.code == 2


def test_the_own_project_is_allowed_with_mine():
    options = perf.read_options(["--project", "finsight", "--mine"])
    assert options.project == "finsight"


def test_quick_makes_the_runs_smaller():
    full = perf.read_options([])
    quick = perf.read_options(["--quick"])
    assert full.sizes.read_requests == 300
    assert quick.sizes.read_requests == 90
    assert quick.sizes.search_requests == 30
    assert quick.sizes.uploads == 4


@pytest.mark.parametrize(
    "arguments",
    [
        ["--web", "http://127.0.0.1:8080", "--api", "http://127.0.0.1:8001"],
        ["--web", "http://127.0.0.1:8080"],
        ["--api", "http://127.0.0.1:8001"],
    ],
)
def test_other_addresses_are_refused_without_mine(arguments):
    with pytest.raises(SystemExit) as stopped:
        perf.read_options(arguments)
    assert stopped.value.code == 2


def test_other_addresses_are_allowed_with_mine():
    options = perf.read_options(["--mine", "--web", "http://127.0.0.1:8080/", "--api", "http://127.0.0.1:8001"])
    assert options.web == "http://127.0.0.1:8080"


# ---------- Error counting in timed (R6) ----------


def run_timed(answer):
    import asyncio

    import httpx2

    result = perf.ScenarioResult("x")

    async def go():
        transport = httpx2.MockTransport(answer)
        async with httpx2.AsyncClient(transport=transport) as client:
            await perf.timed(client, result, "GET", "http://app.test/x")

    asyncio.run(go())
    return result


@pytest.mark.parametrize("code", [302, 404, 422, 500, 503])
def test_an_answer_that_is_not_2xx_is_an_error(code):
    import httpx2

    result = run_timed(lambda request: httpx2.Response(code))
    assert result.errors == 1
    assert result.times_ms == []


def test_a_2xx_answer_is_timed():
    import httpx2

    result = run_timed(lambda request: httpx2.Response(202))
    assert result.errors == 0
    assert len(result.times_ms) == 1


@pytest.mark.parametrize("error_type", ["ConnectError", "ReadTimeout"])
def test_no_answer_is_an_error(error_type):
    import httpx2

    def answer(request):
        raise getattr(httpx2, error_type)("no answer", request=request)

    result = run_timed(answer)
    assert result.errors == 1
    assert result.times_ms == []


# ---------- Upload processing (R5, R7) ----------


def upload_result(ready_seconds, failed: int):
    result = perf.UploadResult()
    result.ready_seconds = ready_seconds
    result.failed_documents = failed
    return result


def test_processing_passes_when_all_are_ready_in_time():
    assert perf.judge_processing(upload_result(1.9, 0)) is True


def test_a_failed_or_missing_document_fails_processing():
    assert perf.judge_processing(upload_result(1.9, 1)) is False


def test_documents_not_ready_in_time_fail_processing():
    assert perf.judge_processing(upload_result(None, 0)) is False
