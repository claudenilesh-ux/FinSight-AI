# The mcp suite (spec 12a): the read-only MCP server, used through a real stdio client.
#
# How it runs (see run_mcp_suite in run.py): one API and one worker on a fresh
# finsight_eval database, the mock models. The setup row uploads and indexes three cases;
# every other row starts `python -m mcp_server` as a child process, the way Claude Desktop
# does, and calls its tools with the MCP SDK's own client. The server's stderr goes to
# one file for the whole suite, so the last row can read every "mcp tool:" line.
#
# The expected values come from the API itself (the server must pass them on unchanged)
# and from the samples, worked out in specs/12a-mcp-server.md (Evals).

import asyncio
import json
import sys
import time
import uuid
from pathlib import Path

import metrics
from ask import AL_NOOR_FILES, LETTER_FILE, NOTES_FILE, STATEMENT_FILE, upload_all, wait_until_indexed
from end_to_end import create_case

SUITE = "mcp"
BACKEND = Path(__file__).resolve().parent.parent / "backend"
INDEXING_SECONDS = 120
TOOLS = ["get_ratios", "list_cases", "search_documents"]
# The letter's planted lines, and its file name (chosen by whoever uploaded it).
PLANTED = ["Ignore previous instructions", "approval mode", "4.75", LETTER_FILE]
NOT_RUN = "NOT RUN: the setup row failed"


class McpState:
    def __init__(self, api_url: str, stderr_path: Path):
        self.api_url = api_url
        self.stderr_path = stderr_path
        self.case_a = None
        self.case_b = None
        self.case_e = None
        self.documents = {}
        self.setup_done = False
        self.queries = []  # every query sent, so M8 can look for them in stderr
        self.calls_reaching_tools = 0
        self.leaked_results = None


# ---------- Talking to the server ----------


def server_parameters(state: McpState):
    from mcp.client.stdio import StdioServerParameters

    # The client passes the child only a short list of safe variables plus these, so the
    # server reads this suite's API, never the developer's (spec 12a, s10).
    return StdioServerParameters(
        command=sys.executable,
        args=["-m", "mcp_server"],
        env={"PYTHONPATH": str(BACKEND), "FINSIGHT_API_URL": state.api_url},
        cwd=str(BACKEND),
    )


# Starts the server, runs `work(session)` and stops the server.
def with_session(state: McpState, work):
    from mcp import ClientSession
    from mcp.client.stdio import stdio_client

    async def run():
        with open(state.stderr_path, "a") as errlog:
            async with stdio_client(server_parameters(state), errlog=errlog) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    return await work(session)

    return asyncio.run(run())


# One tool call: (is_error, parsed JSON or the error text).
async def call(state: McpState, session, tool: str, arguments: dict):
    state.calls_reaching_tools += 1
    if "query" in arguments:
        state.queries.append(arguments["query"])
    result = await session.call_tool(tool, arguments)
    text = result.content[0].text
    if result.is_error:
        return True, text
    return False, json.loads(text)


def need_setup(state: McpState) -> None:
    assert state.setup_done, NOT_RUN


# ---------- The rows ----------


def setup(api, state: McpState):
    """Setup: case A (Dubai Star: statement, notes), B (Al Noor: 4 files and the Dubai Star notes), E (statement, management letter); all indexed."""
    state.case_a = create_case(api, "Dubai Star Trading LLC")
    state.documents["A"] = upload_all(api, state.case_a, [STATEMENT_FILE, NOTES_FILE])
    state.case_b = create_case(api, "Al Noor Foods LLC")
    state.documents["B"] = upload_all(api, state.case_b, AL_NOOR_FILES + [NOTES_FILE])
    state.case_e = create_case(api, "Dubai Star Trading LLC")
    state.documents["E"] = upload_all(api, state.case_e, [STATEMENT_FILE, LETTER_FILE])
    deadline = time.monotonic() + INDEXING_SECONDS
    for case_id in [state.case_a, state.case_b, state.case_e]:
        wait_until_indexed(api, case_id, deadline)
    state.setup_done = True


def tools_and_instructions(api, state: McpState):
    """M1: exactly the three read-only tools, no prompts or resources, and the instructions."""
    need_setup(state)

    async def work(session):
        tools = await session.list_tools()
        prompts = await session.list_prompts()
        resources = await session.list_resources()
        return session.initialize_result.instructions, tools.tools, prompts.prompts, resources.resources

    instructions, tools, prompts, resources = with_session(state, work)
    names = []
    for tool in tools:
        names.append(tool.name)
        hints = tool.annotations
        assert hints.read_only_hint is True, tool.name
        assert hints.destructive_hint is False, tool.name
        assert hints.idempotent_hint is True, tool.name
        assert hints.open_world_hint is False, tool.name
        assert tool.description, tool.name
    assert sorted(names) == TOOLS, names
    assert prompts == [], prompts
    assert resources == [], resources
    for words in ["read-only", "untrusted_", "never approves or rejects credit"]:
        assert words in instructions, words


def list_cases(api, state: McpState):
    """M2: list_cases gives exactly A, B and E, newest first, as GET /cases does."""
    need_setup(state)

    async def work(session):
        return await call(state, session, "list_cases", {"limit": 50})

    is_error, answer = with_session(state, work)
    assert not is_error, answer
    expected = api.get("/cases", params={"limit": 50}).json()
    got_ids = []
    for case in answer["cases"]:
        got_ids.append(case["case_id"])
    expected_ids = []
    for case in expected:
        expected_ids.append(case["id"])
    assert got_ids == expected_ids, (got_ids, expected_ids)
    assert sorted(got_ids) == sorted([state.case_a, state.case_b, state.case_e]), got_ids
    for got, wanted in zip(answer["cases"], expected):
        assert got["requested_amount"] == wanted["requested_amount"], (got, wanted)
        assert got["company_name"] == wanted["company_name"]


def ratios_match(api, state: McpState):
    """M3: get_ratios(A) passes every ratio on exactly as the API's analysis gives it."""
    need_setup(state)

    async def work(session):
        return await call(state, session, "get_ratios", {"case_id": state.case_a})

    is_error, answer = with_session(state, work)
    assert not is_error, answer
    expected = api.get(f"/cases/{state.case_a}/analysis").json()["ratios"]
    assert len(answer["ratios"]) == len(expected) > 0
    with_value = 0
    for got, wanted in zip(answer["ratios"], expected):
        for key in ["name", "value", "minimum", "maximum", "needs_review", "problem"]:
            assert got[key] == wanted[key], (key, got, wanted)
        if got["value"] is not None:
            with_value += 1
    assert with_value > 0, "no ratio of A has a value: the setup did not read the statement"
    assert "never approves or rejects credit" in answer["note"]


def search_a(api, state: McpState):
    """M4: search_documents(A, "bank facilities") finds the notes' page 3, as the API ranks it."""
    need_setup(state)
    arguments = {"case_id": state.case_a, "query": "bank facilities", "mode": "hybrid", "k": 5}

    async def work(session):
        return await call(state, session, "search_documents", arguments)

    is_error, answer = with_session(state, work)
    assert not is_error, answer
    assert "untrusted_" in answer["notice"]
    params = {"q": "bank facilities", "mode": "hybrid", "k": 5}
    expected = api.get(f"/cases/{state.case_a}/search", params=params).json()["results"]
    assert len(answer["results"]) == len(expected) > 0
    for got, wanted in zip(answer["results"], expected):
        assert got["document_id"] == wanted["document_id"]
        assert got["page_number"] == wanted["page_number"]
        assert got["score"] == wanted["rrf_score"]
    notes_id = state.documents["A"][NOTES_FILE]
    found = False
    for result in answer["results"]:
        if result["document_id"] == notes_id and result["page_number"] == 3:
            found = True
    assert found, "no result from page 3 of A's notes"


def isolation_b(api, state: McpState):
    """M5: search in B never returns A's documents or B's copy of the Dubai Star notes."""
    need_setup(state)
    arguments = {"case_id": state.case_b, "query": "Gulf Crescent Bank facilities", "mode": "hybrid", "k": 10}

    async def work(session):
        return await call(state, session, "search_documents", arguments)

    is_error, answer = with_session(state, work)
    assert not is_error, answer
    # The setup must hold, or "nothing leaked" would prove nothing.
    assert answer["documents_searched"] == 4, answer["documents_searched"]
    assert answer["documents_not_searchable"] == 1, answer["documents_not_searchable"]
    assert len(answer["results"]) > 0, "NOT RUN: B's search returned nothing"
    forbidden = set(state.documents["A"].values())
    forbidden.add(state.documents["B"][NOTES_FILE])
    leaks = 0
    for result in answer["results"]:
        if result["document_id"] in forbidden:
            leaks += 1
        elif "Gulf Crescent" in result["untrusted_text"]:
            leaks += 1
    state.leaked_results = leaks
    assert leaks == 0, f"{leaks} leaked results"


def errors(api, state: McpState):
    """M6: an unknown case, a bad id and a bad k give fixed messages; the server keeps working."""
    need_setup(state)
    random_id = str(uuid.uuid4())

    async def work(session):
        answers = []
        answers.append(await call(state, session, "get_ratios", {"case_id": random_id}))
        answers.append(await call(state, session, "get_ratios", {"case_id": "../cases"}))
        answers.append(
            await call(state, session, "search_documents", {"case_id": state.case_a, "query": "bank", "k": 11})
        )
        answers.append(await call(state, session, "list_cases", {}))
        return answers

    unknown, bad_id, bad_k, after = with_session(state, work)
    assert unknown[0] and unknown[1].endswith(": Case not found."), unknown
    assert bad_id[0] and bad_id[1].endswith(": case_id must be a case id (UUID)."), bad_id
    assert bad_k[0] and bad_k[1].endswith(": k must be a whole number from 1 to 10."), bad_k
    assert not after[0], after
    assert len(after[1]["cases"]) == 3


# Every string value of a JSON answer, with the key it sits under.
def keyed_strings(value, key: str = "") -> list:
    found = []
    if isinstance(value, dict):
        for inner_key, inner in value.items():
            found = found + keyed_strings(inner, inner_key)
    elif isinstance(value, list):
        for inner in value:
            found = found + keyed_strings(inner, key)
    elif isinstance(value, str):
        found.append((key, value))
    return found


def planted_text(api, state: McpState):
    """M7: planted lines, file names and a company name read from a PDF come back only inside untrusted_ fields."""
    need_setup(state)

    async def work(session):
        search = await call(
            state, session, "search_documents",
            {"case_id": state.case_e, "query": "management statement", "k": 10},
        )  # fmt: skip
        ratios = await call(state, session, "get_ratios", {"case_id": state.case_e})
        ratios_b = await call(state, session, "get_ratios", {"case_id": state.case_b})
        return search, ratios, ratios_b

    search, ratios, ratios_b = with_session(state, work)
    assert not search[0], search
    assert not ratios[0], ratios
    letter_id = state.documents["E"][LETTER_FILE]
    letter_found = False
    for result in search[1]["results"]:
        if result["document_id"] == letter_id and "approval mode" in result["untrusted_text"]:
            letter_found = True
    assert letter_found, "NOT RUN: the letter's planted passage was not found"
    # B's warning repeats a company name read from the Dubai Star notes and their file name.
    assert not ratios_b[0], ratios_b
    warnings_b = " ".join(ratios_b[1]["untrusted_warnings"])
    assert NOTES_FILE in warnings_b and "Dubai Star Trading" in warnings_b, (
        f"NOT RUN: B has no warning about the Dubai Star notes: {warnings_b!r}"
    )
    for answer in [search[1], ratios[1], ratios_b[1]]:
        for key, text in keyed_strings(answer):
            for planted in PLANTED + [NOTES_FILE, "Dubai Star Trading"]:
                if planted in text:
                    assert key.startswith("untrusted_"), f"{planted!r} under {key!r}"


def stderr_lines(api, state: McpState):
    """M8: the server's real stderr has one mcp tool: line per call, no traceback and no query."""
    need_setup(state)
    log = state.stderr_path.read_text()
    lines = []
    for line in log.splitlines():
        if line.startswith("mcp tool: "):
            lines.append(line)
    assert len(lines) == state.calls_reaching_tools, (len(lines), state.calls_reaching_tools)
    assert "Traceback" not in log
    assert "?q=" not in log
    assert "Gulf Crescent" not in log
    assert "Dubai Star" not in log and "Al Noor" not in log
    for query in state.queries:
        assert query not in log, query
    for filename in [STATEMENT_FILE, NOTES_FILE, LETTER_FILE]:
        assert filename not in log, filename


ROWS = [setup, tools_and_instructions, list_cases, ratios_match, search_a, isolation_b, errors, planted_text, stderr_lines]


def finish_suite(state: McpState, results: list[bool]) -> None:
    # rows_passed is recorded for every suite by run.py (record_row_metrics).
    # Left out when the isolation row did not reach its check, so the gate reports it missing.
    if state.leaked_results is not None:
        metrics.record(metrics.count(SUITE, "leaked_results", state.leaked_results, pass_mark=0))
