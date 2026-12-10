from typing import Optional

from sqlalchemy import Column, Float, ForeignKey, Integer, String, Text
from sqlmodel import Field, SQLModel


class Respondent(SQLModel, table=True):
    """A user's enrolment in a survey (invited to answer).

    One row = one student invited to a survey. The composite primary key
    (survey_id, user_id) prevents duplicates. `submission_date` serves as a
    state marker: NULL until the student has answered, set once
    the survey is submitted.
    """

    __tablename__ = "respondents"

    # Part 1 of the composite key: the survey concerned
    survey_id: Optional[int] = Field(
        default=None,
        sa_column=Column(
            "survey_id", Integer, ForeignKey("surveys.survey_id"), primary_key=True
        ),
    )
    # Part 2 of the composite key: the invited user
    user_id: Optional[int] = Field(
        default=None,
        sa_column=Column(
            "user_id", Integer, ForeignKey("users.user_id"), primary_key=True
        ),
    )

    # Submission date; NULL = the student has not answered yet
    submission_date: Optional[str] = Field(
        default=None, sa_column=Column("submission_date", String)
    )
