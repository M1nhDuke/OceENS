from typing import Optional

from sqlalchemy import Column, Float, ForeignKey, Integer, String, Text
from sqlmodel import Field, SQLModel



class Module(SQLModel, table=True):
    """A teaching (subject + teacher pair) evaluated in a survey.

    A survey covers several modules; each module links a UE, a
    course name and a teacher. Answers (`Answer`) and summaries
    (`Summary`) reference the module concerned.
    """

    __tablename__ = "modules"

    # Technical primary key
    module_id: Optional[int] = Field(
        default=None, sa_column=Column("module_id", Integer, primary_key=True)
    )
    # Name of the course / subject
    name: Optional[str] = Field(default=None, sa_column=Column("name", String))
    # Name of the teacher being evaluated
    teacher: Optional[str] = Field(default=None, sa_column=Column("teacher", String))
    # Teaching unit it belongs to
    ue: Optional[str] = Field(default=None, sa_column=Column("ue", String))
    # True if only one teacher is listed for this module
    one_teacher_in_list: Optional[bool] = Field(
        default=False, sa_column=Column("one_teacher_in_list", Integer)
    )
    # Survey this module belongs to
    survey_id: Optional[int] = Field(
        default=None,
        sa_column=Column("survey_id", Integer, ForeignKey("surveys.survey_id")),
    )
