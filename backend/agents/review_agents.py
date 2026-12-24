# The agents of the multi-agent review (spec 08a): their names, labels, tools, prompts
# and limits.
#
# This file holds only plain names and numbers. It imports nothing from database/ or
# validations/, so the tables, the API models and the web contract can all read it.
#
# The team:
#   balance_sheet_analyst, profit_and_loss_analyst, cash_flow_analyst
#       the three statement analysts; they run at the same time, each with the ratios
#       and figures of its own statement only (least privilege)
#   risk_analyst   searches the documents for red flags
#   writer         drafts the memo from the findings and the risks (no tools)
#   critic         Python, no model: checks the draft and sends it back when it is wrong

from dataclasses import dataclass

REVIEW_AGENTS = [
    "balance_sheet_analyst",
    "profit_and_loss_analyst",
    "cash_flow_analyst",
    "risk_analyst",
    "writer",
    "critic",
]

# The three statement analysts, in this fixed order (findings are read in this order).
ANALYSTS = ["balance_sheet_analyst", "profit_and_loss_analyst", "cash_flow_analyst"]

# What the screen shows for each agent. "memo_agent" is spec 07's single agent: it has
# a label but is not part of the review.
AGENT_LABELS = {
    "balance_sheet_analyst": "Balance sheet analyst",
    "profit_and_loss_analyst": "Profit and loss analyst",
    "cash_flow_analyst": "Cash flow analyst",
    "risk_analyst": "Risk analyst",
    "writer": "Writer",
    "critic": "Critic",
    "memo_agent": "Memo agent",
}

# The statement of each analyst, as problems name it.
STATEMENT_LABELS = {
    "balance_sheet_analyst": "balance sheet",
    "profit_and_loss_analyst": "profit and loss statement",
    "cash_flow_analyst": "cash flow statement",
}

# The ratios each analyst may see and speak about (names of calculations/ratio_rules.py).
ANALYST_RATIOS = {
    "balance_sheet_analyst": ["current_ratio", "overdue_share", "debt_to_equity"],
    "profit_and_loss_analyst": ["net_profit_margin"],
    "cash_flow_analyst": ["debt_service_coverage", "debt_service_coverage_with_new_loan"],
}

# The figures each analyst may see (names of pdf/figures.py).
ANALYST_FIGURES = {
    "balance_sheet_analyst": [
        "total_current_assets",
        "total_assets",
        "total_current_liabilities",
        "short_term_debt",
        "long_term_debt",
        "total_liabilities",
        "total_equity",
        "trade_receivables",
        "receivables_over_60_days_late",
    ],
    "profit_and_loss_analyst": ["revenue", "net_profit"],
    "cash_flow_analyst": [
        "operating_cash_flow",
        "interest_paid",
        "maintenance_spending",
        "principal_due",
        "interest_due",
    ],
}

# The tools each agent may call. The writer and the critic call none.
AGENT_TOOLS = {
    "balance_sheet_analyst": ["get_ratios", "get_figures", "get_page", "submit_findings"],
    "profit_and_loss_analyst": ["get_ratios", "get_figures", "get_page", "submit_findings"],
    "cash_flow_analyst": ["get_ratios", "get_figures", "get_page", "submit_findings"],
    "risk_analyst": ["search_documents", "get_page", "submit_risks"],
    "writer": [],
    "critic": [],
}

# The prompt file of each agent that calls a model (backend/ai/prompts/<name>.v1.md).
# The critic is Python and has no prompt.
AGENT_PROMPTS = {
    "balance_sheet_analyst": "balance_sheet_analyst",
    "profit_and_loss_analyst": "profit_and_loss_analyst",
    "cash_flow_analyst": "cash_flow_analyst",
    "risk_analyst": "risk_analyst",
    "writer": "memo_writer",
}


@dataclass
class AgentLimits:
    """The limits of one agent execution (R7)."""

    step_budget_start: int  # the step budget at the start
    most_steps: int  # the budget grows with each progress step, never above this
    token_budget: int  # tokens in plus tokens out (for the writer: over all its executions)
    seconds: float  # its own time limit (also never past the run's deadline)


# The writer makes one model call per execution and has at most CRITIC_ROUNDS
# executions; its token budget counts all of them. The critic is Python: one step per
# execution and no tokens.
AGENT_LIMITS = {
    "balance_sheet_analyst": AgentLimits(3, 6, 12000, 120),
    "profit_and_loss_analyst": AgentLimits(3, 6, 12000, 120),
    "cash_flow_analyst": AgentLimits(3, 6, 12000, 120),
    "risk_analyst": AgentLimits(4, 8, 15000, 120),
    "writer": AgentLimits(1, 1, 18000, 120),
    "critic": AgentLimits(1, 1, 0, 120),
}

MOST_FINDINGS = 3
MOST_RISKS = 3
CRITIC_ROUNDS = 3

# The whole review: 3 x 6 analyst steps + 8 risk steps + 3 writer + 3 critic steps.
REVIEW_MOST_STEPS = 32
# The whole review: 3 x 12,000 + 15,000 + 18,000 tokens.
REVIEW_TOKEN_BUDGET = 69000

# A review whose worker died is resumed from its checkpoint at most this many times
# (spec 08b). A run that is lost again after that is ended "interrupted".
MOST_RESUMES = 2

# LangGraph's recursion limit for one run (graph steps, not agent steps).
GRAPH_STEP_LIMIT = 25

# The writer's model call: its answer, Ollama's context window and its prompt size.
WRITER_ANSWER_TOKENS = 1500
WRITER_CONTEXT_TOKENS = 8192
MOST_WRITER_PROMPT_CHARACTERS = 16000

# The critic sends at most this many problems back to the writer.
MOST_PROBLEMS_FOR_WRITER = 10

# A refused tool name is cut to this many characters in a problem (R8).
MOST_TOOL_NAME_CHARACTERS = 40

# How one agent execution ended (the agent_tasks table's check uses this list).
AGENT_TASK_STOP_REASONS = [
    "completed",
    "skipped",
    "step_budget",
    "no_progress",
    "repeated_tool_call",
    "timeout",
    "token_budget",
    "model_unavailable",
    "model_output_unusable",
    "sent_back",
    "critic_rounds",
    "interrupted",
    "error",
    # The case used its daily token budget (spec 11b).
    "case_budget",
    # The model provider's daily quota is used up (Gemini's free tier).
    "model_quota",
]

AGENT_TASK_MESSAGES = {
    "completed": "Done.",
    "skipped": "Not needed: none of this statement's ratios has a value.",
    "step_budget": "The agent used all the steps it was allowed.",
    "no_progress": "The agent made no progress in three steps in a row.",
    "repeated_tool_call": "The agent repeated the same tool call.",
    "timeout": "The agent ran out of time.",
    "token_budget": "The agent used its whole token budget.",
    "model_unavailable": "The language model could not be reached.",
    "case_budget": "This case has used its daily model budget. Try again tomorrow.",
    "model_quota": "The language model's daily quota is used up. Try again tomorrow.",
    "model_output_unusable": "The language model did not give a usable answer.",
    "sent_back": "The critic found problems and sent the draft back to the writer.",
    "critic_rounds": "The critic refused the draft in the last round.",
    "interrupted": "This attempt was interrupted (the worker stopped).",
    "error": "Something went wrong in this agent.",
}
