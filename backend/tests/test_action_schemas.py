# The schema sent to the model for an agent action names each tool's own arguments, and
# a wrong citation gets one clear repair note (fix after the Gemini run on the Mac,
# 2026-12-23: citations were written as plain text, so no memo was finished).

import json

from agents.review_agents import AGENT_TOOLS
from agents.tools import (
    CITATION_SHAPES,
    AgentAction,
    ReviewAction,
    check_action,
    review_action_model,
)
from ai.providers import inline_schema


def choices_by_tool(schema: dict) -> dict:
    found = {}
    for choice in inline_schema(schema)["anyOf"]:
        tool = choice["properties"]["tool"]["enum"][0]
        found[tool] = choice
    return found


def test_the_memo_agent_schema_has_one_choice_per_tool():
    choices = choices_by_tool(AgentAction.model_json_schema())
    assert sorted(choices) == sorted(
        ["get_figures", "get_ratios", "search_documents", "get_page", "draft_memo_section", "finish"]
    )
    for choice in choices.values():
        assert choice["required"] == ["tool", "arguments"]
        assert choice["additionalProperties"] is False


def test_a_draft_shows_the_three_citation_objects():
    draft = choices_by_tool(AgentAction.model_json_schema())["draft_memo_section"]
    claim = draft["properties"]["arguments"]["properties"]["claims"]["items"]
    citation = claim["properties"]["citations"]["items"]
    shapes = []
    for shape in citation["anyOf"]:
        assert shape["type"] == "object"
        shapes.append(sorted(shape["properties"]))
    assert sorted(shapes) == [["case"], ["document_id", "page"], ["ratio"]]


def test_each_review_agent_schema_shows_only_its_tools():
    for agent, tools in AGENT_TOOLS.items():
        if len(tools) == 0:
            continue
        model = review_action_model(tools)
        assert issubclass(model, ReviewAction)
        assert sorted(choices_by_tool(model.model_json_schema())) == sorted(tools), agent
        # Made once per agent.
        assert review_action_model(tools) is model


def test_the_analysts_submit_findings_shows_citation_objects():
    tools = AGENT_TOOLS["cash_flow_analyst"]
    submit = choices_by_tool(review_action_model(tools).model_json_schema())["submit_findings"]
    text = json.dumps(submit)
    assert '"document_id"' in text
    assert '"loan_request"' in text


def test_the_checks_stay_the_same():
    # The model class still takes any tool word and any arguments; the tool's own check
    # decides, as before.
    action = review_action_model(["get_ratios"]).model_validate(
        {"tool": "get_ratios", "arguments": {"x": 1}}
    )
    assert action.arguments == {"x": 1}


def test_a_citation_written_as_text_gets_one_note_with_the_shapes():
    action = AgentAction(
        tool="draft_memo_section",
        arguments={
            "section": "overview",
            "claims": [{"template": "Revenue grew.", "citations": ["page 2 of the statement"]}],
        },
    )
    assert check_action(action) == [
        f"arguments for draft_memo_section: claims.0.citations.0 {CITATION_SHAPES}"
    ]


def test_a_bad_document_id_keeps_its_detail():
    action = AgentAction(
        tool="draft_memo_section",
        arguments={
            "section": "overview",
            "claims": [{"template": "x", "citations": [{"document_id": "nope", "page": 1}]}],
        },
    )
    problems = check_action(action)
    assert "arguments for draft_memo_section: claims.0.citations.0.document_id uuid_parsing" in problems
    # The note never repeats the model's own text.
    for problem in problems:
        assert "nope" not in problem


def test_other_argument_errors_keep_their_old_form():
    action = AgentAction(tool="get_page", arguments={"page": 0})
    problems = check_action(action)
    assert "arguments for get_page: document_id missing" in problems
    assert "arguments for get_page: page greater_than_equal" in problems
