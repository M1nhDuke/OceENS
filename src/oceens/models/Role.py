from typing import Optional

from sqlalchemy import Column, Float, ForeignKey, Integer, String, Text
from sqlmodel import Field, SQLModel

class Role(SQLModel, table=True):
    """A role assigned to a user, with its scope.

    The same user can hold several roles (one row per role).
    The `role` value encodes the role AND its scope, e.g.
    `program_manager:INFO`, `campus_manager:Cachan`, or simply `admin`.

    The primary key is composite (user_id, role): a user cannot
    have exactly the same role+scope twice.
    """

    __tablename__ = "roles"

    # Part 1 of the composite key: which user this role belongs to
    user_id: Optional[int] = Field(
        default=None,
        sa_column=Column(
            "user_id", Integer, ForeignKey("users.user_id"), primary_key=True
        ),
    )

    # Part 2 of the composite key: the role + its scope (e.g. "program_manager:INFO")
    # Note: the SQL column is called "name" while the Python attribute is "role"
    role: str = Field(sa_column=Column("name", String, primary_key=True))