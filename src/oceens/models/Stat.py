from sqlalchemy import Column, Integer, String
from sqlmodel import Field, SQLModel


class Stat(SQLModel, table=True):
    """Definition (metadata) of a displayable statistic.

    Describes HOW to present a stat: colour scale, labels, suffix
    (e.g. "%"), which section type it applies to. The actual values
    per survey are stored separately in `stat_values`.
    """

    __tablename__ = "stats"

    # Name of the stat = primary key (e.g. "NPS", "satisfaction")
    name: str = Field(
        sa_column=Column("name", String, primary_key=True)
    )
    # Colour scale used for display (colour thresholds)
    color_scale: str = Field(
        sa_column=Column("color_scale", String, nullable=False)
    )
    # Type de section auquel cette stat s'applique
    section_type: str = Field(
        sa_column=Column("section_type", String, nullable=False)
    )
    # Short label (compact display)
    short: str = Field(
        sa_column=Column("short", String, nullable=False)
    )
    # Full label of the stat
    label: str = Field(
        sa_column=Column("label", String, nullable=False)
    )
    # Suffix shown after the value (e.g. "%", "/10")
    suffix: str = Field(
        sa_column=Column("suffix", String, nullable=False)
    )
    # 1 to show the rate of positive answers explicitly
    show_explicit_positive: int = Field(
        sa_column=Column("show_explicit_positive", Integer, nullable=False)
    )
