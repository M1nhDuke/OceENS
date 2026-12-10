from typing import Optional

from sqlalchemy import Column, Float, ForeignKey, Integer, String, Text
from sqlmodel import Field, SQLModel



class Section(SQLModel, table=True):
    """A section of a survey template, grouping questions.

    Sections structure a template (e.g. "Campus", "Programme",
    "Module/Teacher"). The `section_type` drives the business logic (score
    computation, display in the visualisation) and `order` sets the display
    order.
    """

    __tablename__ = "sections"

    # Technical primary key
    section_id: Optional[int] = Field(
        default=None, sa_column=Column("section_id", Integer, primary_key=True)
    )

    # Survey template the section belongs to
    template_id: Optional[int] = Field(
        default=None,
        sa_column=Column(
            "template_id",
            Integer,
            ForeignKey("templates.template_id"),
        ),
    )

    # Title of the section
    name: Optional[str] = Field(default=None, sa_column=Column("name", String))
    # Display order of the section in the survey
    order: Optional[int] = Field(default=None, sa_column=Column("order", Integer))
    # Section type (e.g. "ME" for module/teacher): drives the business logic
    section_type: Optional[str] = Field(
        default=None, sa_column=Column("section_type", String)
    )