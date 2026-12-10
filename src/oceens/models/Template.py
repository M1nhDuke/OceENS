from typing import Optional

from sqlalchemy import Column, Float, ForeignKey, Integer, String, Text
from sqlmodel import Field, SQLModel



class Template(SQLModel, table=True):
    """A reusable survey template.

    A template defines a survey's structure (its sections and questions)
    without being tied to a particular programme or year. A concrete `Survey`
    instantiates a template for a given programme/semester.
    """

    __tablename__ = "templates"

    # Technical primary key
    template_id: Optional[int] = Field(
        default=None, sa_column=Column("template_id", Integer, primary_key=True)
    )
    # Template label
    name: Optional[str] = Field(default=None, sa_column=Column("name", String))
    # Author/owner of the template
    user_id: Optional[int] = Field(
        default=None, sa_column=Column("user_id", Integer, ForeignKey("users.user_id"))
    )
    # Template usable or archived (stored as 0/1 in the database)
    active: bool = Field(
        default=False,
        sa_column=Column("active", Integer, nullable=False, default=0, server_default="0"),
    )
