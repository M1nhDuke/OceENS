from typing import Optional

from sqlalchemy import Column, String
from sqlmodel import Field, SQLModel


class Setting(SQLModel, table=True):
    """Application setting editable from the admin, as key/value.

    Introduced for the dollar → euro exchange rate: providers publish
    their prices in dollars, the application shows euros, and the rate
    can neither be hard-coded (it moves) nor guessed at runtime (no outgoing
    network call is desirable at startup).

    Deliberately generic and minimal: a settings table avoids adding
    a column to a business table every time a parameter appears. The
    value is stored as text, each caller knowing how to read it back in its
    type.
    """

    __tablename__ = "settings"

    key: Optional[str] = Field(
        default=None, sa_column=Column("key", String, primary_key=True)
    )

    value: Optional[str] = Field(default=None, sa_column=Column("value", String))

    # What this setting is for, shown next to the input field.
    description: Optional[str] = Field(
        default=None, sa_column=Column("description", String)
    )
