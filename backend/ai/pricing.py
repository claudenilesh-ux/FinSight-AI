# What a model call costs (spec 11e). Money is Decimal. Only Gemini has a price, read from
# GEMINI_PRICE_IN_PER_MILLION and GEMINI_PRICE_OUT_PER_MILLION (0 by default: the free
# tier); mock and Ollama models run on this computer and cost nothing.

from decimal import Decimal

from ai.settings import read_settings

ONE_MILLION = Decimal("1000000")


def cost_of(provider: str, tokens_in: int, tokens_out: int) -> Decimal:
    if provider != "gemini":
        return Decimal("0")
    settings = read_settings()
    cost_in = settings.gemini_price_in * tokens_in / ONE_MILLION
    cost_out = settings.gemini_price_out * tokens_out / ONE_MILLION
    return cost_in + cost_out


# The cost as the model call line shows it: "0" when free, else six decimals.
def cost_words(cost: Decimal) -> str:
    if cost == 0:
        return "0"
    return f"{cost:.6f}"
