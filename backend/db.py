import os
from collections.abc import Iterator
from datetime import datetime
from decimal import Decimal
from typing import Annotated
from uuid import UUID, uuid4

from dotenv import load_dotenv
from fastapi import Depends
from sqlalchemy import (
    ARRAY,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    LargeBinary,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    create_engine,
    func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, relationship

load_dotenv()

# pool_pre_ping replaces connections that died, for example when the container restarted.
engine = create_engine(os.environ["DATABASE_URL"], pool_pre_ping=True)


class Base(DeclarativeBase):
    pass


class CaseRow(Base):
    """The credit_cases table. The checks repeat the API rules as a last line of defence."""

    __tablename__ = "credit_cases"
    __table_args__ = (
        CheckConstraint("requested_amount > 0", name="ck_credit_cases_amount_positive"),
        CheckConstraint("currency IN ('AED', 'USD')", name="ck_credit_cases_currency"),
        CheckConstraint("status IN ('draft')", name="ck_credit_cases_status"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    company_name: Mapped[str] = mapped_column(String(200))
    requested_amount: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    currency: Mapped[str] = mapped_column(String(3))
    status: Mapped[str] = mapped_column(String(20), default="draft")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class DocumentRow(Base):
    """An uploaded PDF. The original file is kept so its text can always be re-checked."""

    __tablename__ = "case_documents"
    __table_args__ = (
        UniqueConstraint("case_id", "sha256", name="uq_case_documents_case_file"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    case_id: Mapped[UUID] = mapped_column(ForeignKey("credit_cases.id"))
    filename: Mapped[str] = mapped_column(String(255))
    sha256: Mapped[str] = mapped_column(String(64))
    size_bytes: Mapped[int]
    page_count: Mapped[int]
    # Pages that are probably scans, so nobody mistakes "no text" for "nothing there".
    pages_without_text: Mapped[list[int]] = mapped_column(ARRAY(Integer))
    # ponytail: files live in PostgreSQL; move to object storage if the database gets large.
    # Deferred: loaded only when asked for, so listing documents stays fast.
    content: Mapped[bytes] = mapped_column(LargeBinary, deferred=True)
    uploaded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    pages: Mapped[list["PageRow"]] = relationship(order_by="PageRow.page_number")


class PageRow(Base):
    """The text of one page, so later answers can cite the exact page."""

    __tablename__ = "document_pages"

    document_id: Mapped[UUID] = mapped_column(
        ForeignKey("case_documents.id"), primary_key=True
    )
    page_number: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    text: Mapped[str] = mapped_column(Text)


def get_session() -> Iterator[Session]:
    """One session per request, always closed when the request ends."""
    with Session(engine) as session:
        yield session


# FastAPI calls get_session for each request and passes the result in.
DbSession = Annotated[Session, Depends(get_session)]
