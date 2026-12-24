# Tests for the sample builder (spec 13a, R7): the three-year statement.
# samples/make_sample.py is not on the backend import path, so it is loaded from its file.
# Its writes are under `if __name__ == "__main__":`, so loading it writes nothing.

import importlib.util
from datetime import date
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

from pdf.figures import PageText, find_cells
from pdf.periods import read_page_period
from pdf.reader import extract_pages

SAMPLES = Path(__file__).parents[2] / "samples"


def load_make_sample():
    spec = importlib.util.spec_from_file_location("make_sample", SAMPLES / "make_sample.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# Build the three-year page into tmp_path and read it as the app does.
def three_year_page(tmp_path: Path) -> str:
    make_sample = load_make_sample()
    path = tmp_path / "three-years.pdf"
    make_sample.save_years(
        path,
        "Dubai Star Trading LLC",
        "Statement of profit or loss",
        make_sample.DUBAI_STAR_YEARS,
        make_sample.DUBAI_STAR_THREE_YEARS,
    )
    pages = extract_pages(path.read_bytes())
    assert len(pages) == 1
    return pages[0]


def test_loading_the_builder_writes_no_sample(tmp_path):
    before = {}
    for path in SAMPLES.glob("*.pdf"):
        before[path.name] = path.stat().st_mtime_ns
    load_make_sample()
    after = {}
    for path in SAMPLES.glob("*.pdf"):
        after[path.name] = path.stat().st_mtime_ns
    assert after == before


def test_the_three_year_page_is_a_full_year_ending_in_2025(tmp_path):
    period = read_page_period(three_year_page(tmp_path))
    assert period.frequency == "annual"
    assert period.unclear is False
    assert (period.end_day, period.end_month, period.end_year) == (31, 12, 2025)


def test_the_three_year_page_shows_revenue_for_each_year(tmp_path):
    page = PageText(uuid4(), "three-years.pdf", 1, three_year_page(tmp_path))
    cells = find_cells("revenue", page)
    years = []
    amounts = []
    for cell in cells:
        years.append(cell.year)
        amounts.append(cell.amount)
    assert years == [2025, 2024, 2023]
    assert amounts == [Decimal("4200000"), Decimal("3800000"), Decimal("3200000")]
    assert cells[2].period.end == date(2023, 12, 31)


def test_the_2025_column_equals_the_2025_profit_and_loss():
    make_sample = load_make_sample()
    one_year = {}
    for label, amount in make_sample.DUBAI_STAR[1][1]:
        one_year[label] = amount
    for label, amounts in make_sample.DUBAI_STAR_THREE_YEARS:
        assert amounts[0] == one_year[label], label


def test_the_saved_sample_is_the_built_one(tmp_path):
    saved = extract_pages((SAMPLES / "dubai-star-profit-and-loss-3-years.pdf").read_bytes())
    assert saved == [three_year_page(tmp_path)]
