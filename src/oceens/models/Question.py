from typing import Optional

from sqlalchemy import Column, Float, ForeignKey, Integer, String, Text
from sqlmodel import Field, SQLModel



class Question(SQLModel, table=True):
    """A question belonging to a section of a survey template.

    The `question_type` (e.g. "QCU_Satisfaction", "verbatim") determines the
    answer mode and the statistical treatment. The label is bilingual (FR/EN)
    and `is_optional` says whether the student may skip it.
    """

    __tablename__ = "questions"

    # Section the question belongs to
    section_id: Optional[int] = Field(
        default=None,
        sa_column=Column(
            "section_id", Integer, ForeignKey("sections.section_id")
        ),
    )
    # Technical primary key of the question
    question_id: Optional[int] = Field(
        default=None, sa_column=Column("question_id", Integer, primary_key=True)
    )
    # Question type (drives display and score computation)
    question_type: Optional[str] = Field(
        default=None, sa_column=Column("question_type", String)
    )
    # Language of the question
    language: Optional[str] = Field(default=None, sa_column=Column("language", String))
    # Label in French
    text_fr: Optional[str] = Field(default=None, sa_column=Column("text_fr", Text))
    # Label in English
    text_en: Optional[str] = Field(default=None, sa_column=Column("text_en", Text))
    # True if the answer is optional (stored as 0/1 in the database)
    is_optional: bool = Field(
        default=False,
        sa_column=Column(
            "is_optional", Integer, nullable=False, default=0, server_default="0"
        ),
    )
