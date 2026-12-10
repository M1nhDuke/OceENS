from typing import Optional

from sqlalchemy import Column, Float, ForeignKey, Integer, String, Text
from sqlmodel import Field, SQLModel


class Survey(SQLModel, table=True):
    """A concrete survey: a template instantiated for a programme/year/semester.

    The survey inherits its structure from a `Template`, and targets a programme
    (`program`) for a given school year and semester. The `status`
    drives the lifecycle (see the field below) and `password` optionally
    protects access to the questionnaire.
    """

    __tablename__ = "surveys"

    # Technical primary key
    survey_id: Optional[int] = Field(
        default=None, sa_column=Column("survey_id", Integer, primary_key=True)
    )

    # Survey template this survey inherits its structure from
    template_id: Optional[int] = Field(
        default=None,
        sa_column=Column(
            "template_id",
            Integer,
            ForeignKey("templates.template_id"),
        ),
    )

    # Programme targeted by the survey (programme code)
    program: Optional[str] = Field(
        default=None,
        sa_column=Column(
            "program",
            String,
            ForeignKey("programs.code"),
            nullable=True,
        ),
    )

    # Semester concerned (e.g. "S1", "S2")
    semester: Optional[str] = Field(default=None, sa_column=Column("semester", String))
    # Survey status: 1 = active (open for answers) / 0 = closed
    status: Optional[int] = Field(default=None, sa_column=Column("status", Integer))
    # School year (e.g. "2025-2026")
    school_year: Optional[str] = Field(
        default=None, sa_column=Column("school_year", String)
    )
    # Optional password protecting access to the questionnaire
    password: Optional[str] = Field(default=None, sa_column=Column("password", String))