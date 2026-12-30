# The shape of a case's knowledge graph and of the two questions it answers (spec 13b).
# Python builds every node from the engine's analysis, so every amount is the engine's
# (hard rule 2). No node holds document text (hard rule 4).
#
# Every field of a node is always sent, null when it is empty. Amounts, values and limits
# are Decimal, so they come out as JSON strings, exactly as in /analysis.

from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


# The case itself. Its id is "case:<case id>".
class CaseNode(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    kind: Literal["case"]
    case_id: UUID


# One checked document of the case. Its id is "document:<document id>".
class DocumentNode(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    kind: Literal["document"]
    document_id: UUID
    filename: str
    document_type: str
    use_for_calculations: bool


# One page that a found figure was read from. Its id is "page:<document id>:<page number>".
class PageNode(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    kind: Literal["page"]
    document_id: UUID
    filename: str
    page_number: int


# One figure of the analysis, the new loan's payments included. Its id is "figure:<name>".
class FigureNode(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    kind: Literal["figure"]
    name: str
    status: Literal["found", "missing", "unclear"]
    amount: Decimal | None
    currency: str | None
    year: int | None
    problem: str | None
    # True when an analyst entered it by hand (spec 17). It then has no page.
    entered_by_analyst: bool


# One ratio of the analysis. Its id is "ratio:<name>".
class RatioNode(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    kind: Literal["ratio"]
    name: str
    value: Decimal | None
    unit: Literal["times", "percent"]
    minimum: Decimal | None
    maximum: Decimal | None
    needs_review: bool | None
    problem: str | None


# Any node. The "kind" field says which of the five models it is.
GraphNode = Annotated[
    CaseNode | DocumentNode | PageNode | FigureNode | RatioNode,
    Field(discriminator="kind"),
]

EdgeKind = Literal["has_document", "has_page", "found_on", "uses", "from_loan_request"]


# One link between two nodes, by their ids.
class GraphEdge(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: str
    target: str
    kind: EdgeKind


# The whole graph of one case: GET /cases/{case_id}/graph.
class CaseGraph(BaseModel):
    model_config = ConfigDict(extra="forbid")

    case_id: UUID
    nodes: list[GraphNode]
    edges: list[GraphEdge]
    # Documents still being read, or that failed: their figures are not in the graph.
    documents_processing: int
    documents_failed: int


# One figure that a ratio uses, and the page it was taken from (null when there is none).
class SourceFigure(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    status: Literal["found", "missing", "unclear"]
    amount: Decimal | None
    currency: str | None
    filename: str | None
    page_number: int | None
    entered_by_analyst: bool


# One document behind a ratio.
class SourceDocument(BaseModel):
    model_config = ConfigDict(extra="forbid")

    document_id: UUID
    filename: str


# "Where does this ratio come from?": GET /cases/{case_id}/graph/ratios/{name}/sources.
class RatioSources(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ratio: RatioNode
    figures: list[SourceFigure]
    documents: list[SourceDocument]
    # The names of the figures that were not found (missing or unclear).
    missing: list[str]
    documents_processing: int
    documents_failed: int


# "Which ratios use a figure taken from this file?":
# GET /cases/{case_id}/graph/documents/{document_id}/ratios.
class DocumentRatios(BaseModel):
    model_config = ConfigDict(extra="forbid")

    document: DocumentNode
    figures: list[FigureNode]
    ratios: list[RatioNode]
    documents_processing: int
    documents_failed: int
