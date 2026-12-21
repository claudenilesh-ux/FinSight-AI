# This file connects to the PostgreSQL database and describes its tables.
# Each class below is one table, and each attribute is one column.
# SQLAlchemy lets us work with Python objects instead of writing SQL by hand.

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

# Read settings, such as the database password, from the .env file.
load_dotenv()

# pool_pre_ping replaces connections that died, for example when the container restarted.
engine = create_engine(os.environ["DATABASE_URL"], pool_pre_ping=True)


# Every table class is built on Base, so SQLAlchemy knows about all of them.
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
    # Numeric(14, 2) means up to 14 digits, 2 of them after the decimal point.
    requested_amount: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    currency: Mapped[str] = mapped_column(String(3))
    # Every new case starts as a draft.
    status: Mapped[str] = mapped_column(String(20), default="draft")
    # The database fills in the current time by itself.
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class DocumentRow(Base):
    """An uploaded PDF. The original file is kept so its text can always be re-checked."""

    __tablename__ = "case_documents"
    __table_args__ = (
        # The same file cannot be saved twice in one case.
        UniqueConstraint("case_id", "sha256", name="uq_case_documents_case_file"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    # A foreign key is a link: this document belongs to that case.
    case_id: Mapped[UUID] = mapped_column(ForeignKey("credit_cases.id"))
    filename: Mapped[str] = mapped_column(String(255))
    # A fingerprint of the file. Two identical files have the same fingerprint.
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
    # document.pages gives all the pages of this document, in order.
    pages: Mapped[list["PageRow"]] = relationship(order_by="PageRow.page_number")


class PageRow(Base):
    """The text of one page, so later answers can cite the exact page."""

    __tablename__ = "document_pages"

    # Document id and page number together identify one page.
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
