from typing import Optional

from sqlalchemy import Column, Float, ForeignKey, Integer, String, Text
from sqlmodel import Field, SQLModel

class Submission(SQLModel, table=True):
    """A complete set of answers sent for a survey (one "paper" handed in).

    A submission groups all the `Answer`s of one filling-in. It is
    anonymous in that it is not linked to a `User`: only the link to the
    survey and the timestamp are kept.
    """

    __tablename__ = "submissions"

    # Auto-incremented technical primary key
    submission_id: Optional[int] = Field(
        default=None,
        sa_column=Column(
            "submission_id",
            Integer,
            primary_key=True,
            autoincrement=True,
        ),
    )

    # Survey this submission relates to (required)
    survey_id: Optional[int] = Field(
        default=None,
        sa_column=Column(
            "survey_id",
            Integer,
            ForeignKey("surveys.survey_id"),
            nullable=False,
        ),
    )

    # Creation timestamp of the submission
    created_at: Optional[str] = Field(
        default=None,
        sa_column=Column("created_at", String),
    )