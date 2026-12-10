from typing import Optional

from sqlalchemy import Column, Float, ForeignKey, Integer, String, Text
from sqlmodel import Field, SQLModel

class Summary(SQLModel, table=True):
    """LLM summary of free-text answers, generated asynchronously.

    The `oceens.summaries_generator_daemon` daemon processes the pending rows and
    fills `summary_text` (HTML) and `metadata_text`. The `http_status` field
    serves as the queue's state marker:
    - 0: waiting to be generated;
    - 200: summary generated successfully;
    - 504 / other: failed (timeout, model not found...).
    """

    __tablename__ = "summaries"

    # Auto-incremented technical primary key
    summary_id: Optional[int] = Field(
        default=None,
        sa_column=Column(
            "summary_id",
            Integer,
            primary_key=True,
            autoincrement=True,
        ),
    )

    # Survey the summary concerns (required)
    survey_id: Optional[int] = Field(
        default=None,
        sa_column=Column(
            "survey_id",
            Integer,
            ForeignKey("surveys.survey_id"),
            nullable=False,
        ),
    )

    # Module concerned (null if the summary does not target a specific module)
    module_id: Optional[int] = Field(
        default=None,
        sa_column=Column(
            "module_id",
            Integer,
            ForeignKey("modules.module_id"),
            nullable=True,
        ),
    )

    # Teacher concerned (null if not applicable)
    teacher: Optional[str] = Field(
        default=None,
        sa_column=Column("teacher", String, ForeignKey("modules.teacher"), nullable=True),
    )

    # Question whose free-text answers are summarised
    question_id: Optional[int] = Field(
        default=None,
        sa_column=Column("question_id", Integer, ForeignKey("questions.question_id")),
    )

    # LLM prompt used to generate this summary
    prompt_id: Optional[int] = Field(
        default=None,
        sa_column=Column("prompt_id", Integer, ForeignKey("prompts.prompt_id")),
    )

    # Queue state: 0 = to generate, 200 = OK, 504/other = failed
    http_status: Optional[int] = Field(
        default=None, sa_column=Column("http_status", Integer)
    )

    # Summary text (HTML rendered from the LLM's markdown)
    summary_text: Optional[str] = Field(sa_column=Column("summary_text", Text))

    # Generation metadata (model, duration, token count...) as text
    metadata_text: Optional[str] = Field(sa_column=Column("metadata_text", Text))

    # ─── Usage, for computing cost ───────────────────────────────────────────
    #
    # `metadata_text` already carries the model and the throughput, but as a
    # sentence: impossible to sum. These three columns store the
    # real usage returned by the provider, the only honest basis for a
    # cost — the price itself lives in `llm_model_prices` and can therefore be
    # corrected afterwards without rewriting history.
    #
    # NULL = information not provided (summaries generated before this
    # feature, or a provider that does not expose its counters). The cost
    # is then marked unknown, never estimated.

    # Model actually used, as returned by the provider. Stored here
    # because the prompt may have changed model since generation.
    model_used: Optional[str] = Field(
        default=None, sa_column=Column("model_used", String)
    )

    input_tokens: Optional[int] = Field(
        default=None, sa_column=Column("input_tokens", Integer)
    )

    output_tokens: Optional[int] = Field(
        default=None, sa_column=Column("output_tokens", Integer)
    )