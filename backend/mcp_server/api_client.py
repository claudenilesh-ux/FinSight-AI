# The MCP server's only way to the FinSight API (spec 12a, R4 and R8).
#
# It sends only GET requests, to three fixed paths. Every failure becomes a ToolError with
# a fixed message: never the API's body, never an exception's text and never the URL
# (the search URL holds the analyst's question). raise_for_status is never called,
# because its message holds the full URL.

import re
from uuid import UUID

import httpx2
from mcp.server.mcpserver.exceptions import ToolError

# The three paths the tools may call; {case_id} is always a canonical UUID.
CASES_PATH = "/cases"
ANALYSIS_PATH = "/cases/{case_id}/analysis"
SEARCH_PATH = "/cases/{case_id}/search"

# Seconds per request. A search embeds the question (15 s deadline) and then reads the
# database, so it gets more time than the other two.
SHORT_TIMEOUT = 10
SEARCH_TIMEOUT = 40

CASE_ID_MESSAGE = "case_id must be a case id (UUID)."
UNREACHABLE = "The FinSight API could not be reached at FINSIGHT_API_URL."
TOO_SLOW = "The FinSight API did not answer in time."
UNREADABLE = "The FinSight API gave an answer the tool cannot read."
CASE_NOT_FOUND = "Case not found."
SEARCH_DOWN = "Search is not available right now."
REFUSED = "The FinSight API refused the request"

# A field name from a 422 answer is shown only when it has this plain shape.
FIELD_NAME = re.compile(r"[a-z_]{1,40}")


# The canonical form of a case id ("3f2c...-..."), or a ToolError.
# uuid.UUID also reads "{...}", "urn:uuid:..." and ids without hyphens; only the
# canonical form (any letter case) is accepted, so the path is always plain.
def canonical_case_id(case_id) -> str:
    if not isinstance(case_id, str):
        raise ToolError(CASE_ID_MESSAGE)
    try:
        parsed = UUID(case_id)
    except ValueError:
        raise ToolError(CASE_ID_MESSAGE) from None
    canonical = str(parsed)
    if canonical != case_id.lower():
        raise ToolError(CASE_ID_MESSAGE)
    return canonical


# The field names of a 422 answer: the last part of each error's "loc", when plain.
def refused_field_names(response: httpx2.Response) -> list[str]:
    names = []
    try:
        body = response.json()
    except ValueError:
        return names
    if not isinstance(body, dict):
        return names
    errors = body.get("detail")
    if not isinstance(errors, list):
        return names
    for error in errors:
        if not isinstance(error, dict):
            continue
        location = error.get("loc")
        if not isinstance(location, list) or len(location) == 0:
            continue
        last = location[-1]
        if not isinstance(last, str) or FIELD_NAME.fullmatch(last) is None:
            continue
        if last not in names:
            names.append(last)
    return names


def refused_message(response: httpx2.Response) -> str:
    names = refused_field_names(response)
    if len(names) == 0:
        return REFUSED + "."
    return REFUSED + ": " + ", ".join(names) + "."


class ApiClient:
    """GET requests to the FinSight API, with fixed error messages."""

    # transport is only given by tests, to answer without a real API.
    def __init__(self, base_url: str, transport: httpx2.BaseTransport | None = None):
        self.base_url = base_url
        self.transport = transport

    # One GET. Returns the parsed JSON body of a 200 answer.
    #   path       one of the three paths above, with a canonical case id
    #   case_path  True for the paths of one case (a 404 there means "Case not found.")
    def get_json(self, path: str, params: dict, timeout: float, case_path: bool):
        try:
            with httpx2.Client(
                base_url=self.base_url,
                timeout=timeout,
                transport=self.transport,
                trust_env=False,
            ) as client:
                response = client.get(path, params=params)
        except httpx2.TimeoutException:
            raise ToolError(TOO_SLOW) from None
        except (httpx2.HTTPError, httpx2.InvalidURL):
            raise ToolError(UNREACHABLE) from None
        return read_answer(response, case_path)

    def list_cases(self, limit: int):
        return self.get_json(CASES_PATH, {"limit": limit}, SHORT_TIMEOUT, case_path=False)

    def analysis(self, case_id: str):
        path = ANALYSIS_PATH.format(case_id=case_id)
        return self.get_json(path, {}, SHORT_TIMEOUT, case_path=True)

    def search(self, case_id: str, query: str, mode: str, k: int):
        path = SEARCH_PATH.format(case_id=case_id)
        params = {"q": query, "mode": mode, "k": k}
        return self.get_json(path, params, SEARCH_TIMEOUT, case_path=True)


# The body of a 200 answer, or the fixed message for its status.
def read_answer(response: httpx2.Response, case_path: bool):
    code = response.status_code
    if code == 200:
        try:
            return response.json()
        except ValueError:
            raise ToolError(UNREADABLE) from None
    if code == 404 and case_path:
        raise ToolError(CASE_NOT_FOUND)
    if code == 422:
        raise ToolError(refused_message(response))
    if code == 503:
        raise ToolError(SEARCH_DOWN)
    raise ToolError(f"The FinSight API answered {code}.")
