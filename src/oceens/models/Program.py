from typing import Optional

from sqlalchemy import Column, Float, ForeignKey, Integer, String, Text
from sqlmodel import Field, SQLModel

class Program(SQLModel, table=True):
    """An EPF programme (degree track), e.g. "INFO", "GEN".

    The primary key is the programme's `code` (not a technical ID): it is
    what appears in role scopes (`program_manager:<code>`)
    and on surveys (`Survey.program`).
    """

    __tablename__ = "programs"

    # Programme code = business primary key (e.g. "INFO")
    code: str = Field(sa_column=Column("code", String, primary_key=True))

    # Readable label of the programme
    name: str = Field(sa_column=Column("name", String, nullable=False))

    # Campus the programme belongs to
    campus: str = Field(sa_column=Column("campus", String, nullable=False))