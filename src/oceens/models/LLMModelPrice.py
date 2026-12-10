from typing import Optional

from sqlalchemy import Column, Float, ForeignKey, Integer, String
from sqlmodel import Field, SQLModel


class LLMModelPrice(SQLModel, table=True):
    """Price of an LLM model. All amounts are **in euros**.

    Prices change without notice and each school can add its own
    provider: keeping them in the database rather than hard-coded avoids a
    release every time a price list changes.

    Two components, added together:

    - a **flat fee per generation** (`flat_cost_min` / `flat_cost_max`), for
      models whose cost is not measured per token. The school's self-hosted LLM
      falls into this case: GPU, electricity and server
      depreciation, brought down to one call, cost 2 to 5 cents "all included". So it
      is not free, contrary to what one naturally assumes
      of a self-hosted service;
    - a **price per million tokens**, for commercial providers that
      bill by usage.

    The flat fee is a *range* because the starting information is
    one. Squashing "2 to 5 cents" into an average would show a precision
    the measurement does not have. An exact price is entered with min = max.

    A model with no row here is not an error: the cost is marked "not
    computable" rather than guessed at random. A wrong price would be worse than a
    missing one, since it would be shown as a real amount.
    """

    __tablename__ = "llm_model_prices"

    price_id: Optional[int] = Field(
        default=None,
        sa_column=Column("price_id", Integer, primary_key=True, autoincrement=True),
    )

    # Provider concerned. NULL = generic price, applied to this model name
    # whatever the provider (useful for OpenAI-compatible endpoints
    # that serve the same model under the same name).
    provider_id: Optional[int] = Field(
        default=None,
        sa_column=Column(
            "provider_id",
            Integer,
            ForeignKey("llm_providers.provider_id"),
            nullable=True,
        ),
    )

    # Model identifier as sent to the provider (e.g. "claude-opus-5").
    model: Optional[str] = Field(sa_column=Column("model", String, nullable=False))

    # Flat fee per generation, in euros. Low and high bound: min == max
    # when the cost is known exactly, min == max == 0 for a model
    # billed only by usage.
    flat_cost_min: float = Field(
        default=0.0,
        sa_column=Column("flat_cost_min", Float, nullable=False, default=0.0),
    )

    flat_cost_max: float = Field(
        default=0.0,
        sa_column=Column("flat_cost_max", Float, nullable=False, default=0.0),
    )

    # Price in euros per million tokens. Providers publish in dollars
    # per million: the million is kept as the entry unit (dividing at
    # entry would invite a three-zeros mistake), but the conversion to
    # euros is done when saving, so that every amount
    # in the application is in the same currency.
    input_price_per_mtok: float = Field(
        default=0.0,
        sa_column=Column("input_price_per_mtok", Float, nullable=False, default=0.0),
    )

    output_price_per_mtok: float = Field(
        default=0.0,
        sa_column=Column("output_price_per_mtok", Float, nullable=False, default=0.0),
    )

    # Free comment (date the price was read, tier, link to the price list).
    note: Optional[str] = Field(default=None, sa_column=Column("note", String))
