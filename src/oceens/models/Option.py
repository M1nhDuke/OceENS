from typing import Optional

from sqlalchemy import Column, Float, ForeignKey, Integer, String, Text
from sqlmodel import Field, SQLModel



class Option(SQLModel, table=True):
    """An answer option offered for a choice question.

    Each option has a bilingual label (FR/EN) and an `is_positive` flag
    used to compute the satisfaction statistics (a "positive" answer
    counts in favour in the score).
    """

    __tablename__ = "options"

    # Question this option belongs to
    question_id: Optional[int] = Field(
        default=None,
        sa_column=Column(
            "question_id",
            Integer,
            ForeignKey("questions.question_id"),
        ),
    )
    # Technical primary key of the option
    option_id: Optional[int] = Field(
        default=None, sa_column=Column("option_id", Integer, primary_key=True)
    )
    # Option label in French
    text_fr: Optional[str] = Field(default=None, sa_column=Column("text_fr", Text))
    # Option label in English
    text_en: Optional[str] = Field(default=None, sa_column=Column("text_en", Text))
    # 1 if the option counts as a "positive" answer for the satisfaction score
    is_positive: Optional[int] = Field(
        default=None, sa_column=Column("is_positive", Integer)
    )
