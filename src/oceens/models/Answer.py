from typing import Optional

from sqlalchemy import Column, Float, ForeignKey, Integer, String, Text
from sqlmodel import Field, SQLModel

class Answer(SQLModel, table=True):
    """One individual answer to a question, within a submission.

    A submission (`Submission`) groups all of a student's answers to
    a survey. Depending on the question type:
    - choice question: `option_id` is set (the chosen option);
    - open question (free text): `value` holds the free text.
    `module_id`/`teacher` specify the teaching concerned for the
    module/teacher sections.
    """

    __tablename__ = "answers"

    # Auto-incremented technical primary key
    answer_id: Optional[int] = Field(
        default=None,
        sa_column=Column("answer_id", Integer, primary_key=True, autoincrement=True),
    )

    # Submission this answer belongs to (required)
    submission_id: Optional[int] = Field(
        default=None,
        sa_column=Column(
            "submission_id",
            Integer,
            ForeignKey("submissions.submission_id"),
            nullable=False,
        ),
    )

    # Course/teaching concerned (null for questions outside a module)
    module_id: Optional[int] = Field(
        default=None,
        sa_column=Column(
            "module_id",
            Integer,
            ForeignKey("modules.module_id"),
            nullable=True,
        ),
    )

    # Name of the teacher concerned (copied for aggregating teacher scores)
    teacher: Optional[str] = Field(
        default=None,
        sa_column=Column("teacher", String, nullable=True),
    )

    # Question being answered
    question_id: Optional[int] = Field(
        default=None,
        sa_column=Column("question_id", Integer, ForeignKey("questions.question_id")),
    )

    # Chosen option (for choice questions; null for free text)
    option_id: Optional[int] = Field(
        default=None,
        sa_column=Column("option_id", Integer, ForeignKey("options.option_id")),
    )

    # Free text value (for open questions; null for a choice)
    value: Optional[str] = Field(default=None, sa_column=Column("value", Text))