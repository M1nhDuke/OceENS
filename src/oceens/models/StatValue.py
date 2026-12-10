from typing import Optional

from sqlalchemy import Column, Float, ForeignKey, Integer, String
from sqlmodel import Field, SQLModel


class StatValue(SQLModel, table=True):
    """Value of a statistic computed for a given survey.

    E.g. for survey 12, the "NPS" stat is 42.0. The stat's definition
    (colour scale, label, etc.) is in the `stats` table; here we only
    store the numeric value per (survey, stat name).

    Composite primary key (survey_id, name): a single value per stat and
    per survey.
    """

    __tablename__ = "stat_values"

    # Part 1 of the key: which survey this value relates to
    survey_id: Optional[int] = Field(
        default=None,
        sa_column=Column(
            "survey_id",
            Integer,
            ForeignKey("surveys.survey_id"),
            primary_key=True,
        ),
    )
    # Part 2 of the key: name of the stat (logical reference to stats.name)
    name: str = Field(
        sa_column=Column("name", String, primary_key=True)
    )
    # The computed numeric value
    value: float = Field(sa_column=Column("value", Float, nullable=False))
