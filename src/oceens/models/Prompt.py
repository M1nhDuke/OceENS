from typing import Optional

from sqlalchemy import Column, Float, ForeignKey, Integer, String, Text
from sqlmodel import Field, SQLModel


class Prompt(SQLModel, table=True):
    """An LLM prompt used to generate summaries of free-text answers.

    The `prompt_text` contains the literal marker `{ANSWERS}`, which will be
    replaced by the real answers at generation time. The
    `model` field says which model to use on the LLM provider's side.
    """

    __tablename__ = "prompts"

    # Auto-incremented technical primary key
    prompt_id: Optional[int] = Field(
        default=None,
        sa_column=Column(
            "prompt_id",
            Integer,
            primary_key=True,
            autoincrement=True,
        ),
    )

    # Readable description of the prompt (what it is for)
    description: Optional[str] = Field(sa_column=Column("description", String))

    # Name of the LLM model to use (e.g. "llama2", "gpt-4")
    model: Optional[str] = Field(sa_column=Column("model", String))

    # The prompt text, containing the {ANSWERS} marker to substitute
    prompt_text: Optional[str] = Field(sa_column=Column("prompt_text", Text))

    # LLM provider to use (nullable FK to llm_providers).
    # NULL = falls back to the default provider (Ollama EPF): prompts
    # created before the multi-provider config keep working.
    provider_id: Optional[int] = Field(
        default=None,
        sa_column=Column(
            "provider_id",
            Integer,
            ForeignKey("llm_providers.provider_id"),
            nullable=True,
        ),
    )