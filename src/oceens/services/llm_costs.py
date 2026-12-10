"""Computing the real cost of LLM-generated summaries. Amounts **in euros**.

The cost is *measured*, not estimated: it crosses what was really consumed
at generation time (`Summary.input_tokens` / `output_tokens`) with the
price list in `llm_model_prices`.

Two components add up for each summary:

- a **flat fee per generation**, for models whose cost is not measured
  per token. The school's self-hosted LLM costs 2 to 5 cents "all included"
  (GPU, electricity, depreciation): self-hosted does not mean free;
- a **per-token cost**, for providers billing by usage.

All totals are **ranges** `(min, max)`. When a price is
known exactly, min and max are equal and the display reduces itself to
a single amount: so there are not two computation paths to maintain, and an
input imprecision can never get lost along the way.

Three things stay out of the pricing, and are counted separately rather
than approximated:

- summaries generated before the counters were added (NULL columns) — the
  tokens consumed were never recorded, the history cannot be recovered;
- those whose provider does not expose its counters;
- those whose model has no price recorded.
"""

import logging

from sqlmodel import select

from oceens.models import LLMModelPrice, Prompt, Summary, Survey

logger = logging.getLogger("uvicorn.error")

TOKENS_PER_PRICE_UNIT = 1_000_000


def load_price_table(session):
    """Loads the price list as a lookup dictionary.

    Two keys per price: `(provider_id, model)` for a provider-specific
    price, and `(None, model)` for a generic price. A single query
    is thus enough to price a whole batch of summaries.
    """
    prices = {}
    for price in session.exec(select(LLMModelPrice)).all():
        prices[(price.provider_id, price.model)] = price
    return prices


def find_price(prices, provider_id, model):
    """Returns the applicable price, or None if there is none.

    The provider-specific price wins over the generic price: two
    providers can serve the same model name at different prices
    (a negotiated deal, a reseller), and the most specific wins.
    """
    if not model:
        return None
    return prices.get((provider_id, model)) or prices.get((None, model))


def summary_cost(summary_row, prices, provider_id=None):
    """Cost of a summary, in euros, as `(min, max)`.

    Returns `None` when the cost is unknown — counters missing or model
    without a price. Not to be confused with `(0.0, 0.0)`, which is a zero cost
    perfectly known.
    """
    if summary_row.input_tokens is None and summary_row.output_tokens is None:
        return None

    price = find_price(prices, provider_id, summary_row.model_used)
    if price is None:
        return None

    tokens_in = summary_row.input_tokens or 0
    tokens_out = summary_row.output_tokens or 0

    # The per-token part is exact: only the flat fee carries uncertainty.
    token_cost = (
        tokens_in * price.input_price_per_mtok
        + tokens_out * price.output_price_per_mtok
    ) / TOKENS_PER_PRICE_UNIT

    return (
        price.flat_cost_min + token_cost,
        price.flat_cost_max + token_cost,
    )


def _blank_report():
    return {
        "cost_min": 0.0,
        "cost_max": 0.0,
        "input_tokens": 0,
        "output_tokens": 0,
        "summaries_priced": 0,  # summaries actually priced
        "summaries_unpriced": 0,  # compteurs ou tarif manquants
        "models": {},  # breakdown per model, for display
    }


def _accumulate(report, summary_row, cost):
    """Adds a summary to the report, priced or not."""
    model = summary_row.model_used or "modèle inconnu"
    entry = report["models"].setdefault(
        model,
        {"cost_min": 0.0, "cost_max": 0.0, "input_tokens": 0, "output_tokens": 0,
         "summaries": 0, "unpriced": 0},
    )
    entry["summaries"] += 1

    if cost is None:
        report["summaries_unpriced"] += 1
        entry["unpriced"] += 1
        return

    cost_min, cost_max = cost
    tokens_in = summary_row.input_tokens or 0
    tokens_out = summary_row.output_tokens or 0

    report["summaries_priced"] += 1
    report["cost_min"] += cost_min
    report["cost_max"] += cost_max
    report["input_tokens"] += tokens_in
    report["output_tokens"] += tokens_out

    entry["cost_min"] += cost_min
    entry["cost_max"] += cost_max
    entry["input_tokens"] += tokens_in
    entry["output_tokens"] += tokens_out


def _provider_by_prompt(session):
    """Maps each prompt to its provider, for choosing the price."""
    return {
        prompt.prompt_id: prompt.provider_id
        for prompt in session.exec(select(Prompt)).all()
    }


def survey_cost(session, survey_id):
    """Cumulative cost of a survey's successful summaries.

    Only successful summaries (`http_status == 200`) are counted: a
    call that failed before generation is not billed, and including it would inflate
    the total for nothing.
    """
    prices = load_price_table(session)
    providers = _provider_by_prompt(session)

    report = _blank_report()
    rows = session.exec(
        select(Summary).where(
            Summary.survey_id == survey_id,
            Summary.http_status == 200,
        )
    ).all()

    for row in rows:
        provider_id = providers.get(row.prompt_id)
        _accumulate(report, row, summary_cost(row, prices, provider_id))

    report["summaries_total"] = len(rows)
    return report


def global_cost(session):
    """Cumulative cost of every summary, with the breakdown per survey.

    A single pass over the table: the price lists and the
    prompt/provider mapping are loaded once, not once per survey.
    """
    prices = load_price_table(session)
    providers = _provider_by_prompt(session)

    total = _blank_report()
    per_survey = {}

    rows = session.exec(select(Summary).where(Summary.http_status == 200)).all()

    for row in rows:
        provider_id = providers.get(row.prompt_id)
        cost = summary_cost(row, prices, provider_id)

        _accumulate(total, row, cost)

        survey_report = per_survey.setdefault(row.survey_id, _blank_report())
        _accumulate(survey_report, row, cost)
        survey_report["summaries_total"] = survey_report.get("summaries_total", 0) + 1

    total["summaries_total"] = len(rows)

    # Survey labels, so the table is readable without an extra
    # join on the template side.
    labels = {survey.survey_id: survey for survey in session.exec(select(Survey)).all()}

    return total, per_survey, labels


def format_amount(amount_eur):
    """Renders an amount in euros, the French way (decimal comma).

    A summary costs a few cents: rounding to two decimals
    would show "0,00 €" for a small batch. So we keep more decimals
    while the amount is small, without ever going beyond what the data
    supports.
    """
    if amount_eur is None:
        return "—"
    if amount_eur == 0:
        return "0,00 €"
    if amount_eur < 0.01:
        text = f"{amount_eur:.4f}"
    else:
        text = f"{amount_eur:.2f}"
    return text.replace(".", ",") + " €"


def format_cost(cost_min, cost_max=None):
    """Renders a cost range.

    Reduces to a single amount when both bounds coincide: showing
    "1,40 € to 1,40 €" would suggest a non-existent uncertainty, while
    showing "1,40 €" for a real range would hide the opposite.
    """
    if cost_min is None:
        return "—"
    if cost_max is None or abs(cost_max - cost_min) < 1e-9:
        return format_amount(cost_min)
    return f"{format_amount(cost_min)} à {format_amount(cost_max)}"
