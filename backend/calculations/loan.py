# Works out what the requested loan costs.

from decimal import ROUND_HALF_UP, Decimal

from validations.results import Figure


# What the company must pay for the new loan in the first year.
def loan_payments(
    amount: Decimal, currency: str, months: int | None, yearly_rate: Decimal | None
) -> Figure:
    # Older cases were saved without these two values.
    if months is None or yearly_rate is None:
        return Figure(
            name="new_loan_payments",
            status="missing",
            problem="This case was created without a loan length and interest rate.",
        )

    # 8 percent a year is 0.08 a year. Divide by 12 to get the rate for one month.
    monthly_rate = yearly_rate / 100 / 12

    if monthly_rate == 0:
        # No interest: share the loan equally between the months.
        monthly_payment = amount / months
    else:
        # The standard bank formula for equal monthly payments. Each payment covers
        # that month's interest, and the rest pays back part of the loan.
        # ** means "to the power of".
        monthly_payment = amount * monthly_rate / (1 - (1 + monthly_rate) ** -months)

    # Round to 2 decimals, because nobody can pay a part of a cent.
    monthly_payment = monthly_payment.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    # A loan shorter than a year has fewer than 12 payments.
    payments_in_first_year = min(months, 12)

    return Figure(
        name="new_loan_payments",
        status="found",
        amount=monthly_payment * payments_in_first_year,
        currency=currency,
    )
