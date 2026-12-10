from typing import Optional

from sqlalchemy import Column, Integer, String
from sqlmodel import Field, SQLModel


class User(SQLModel, table=True):
    """A user of the application, identified by their email address.

    The identity comes from Microsoft Entra ID (Azure AD): at sign-in, we
    find (or create) the `users` row matching the Microsoft email.
    Roles and their scope are stored separately in the `roles` table.
    """

    __tablename__ = "users"

    # Auto-incremented technical primary key
    user_id: Optional[int] = Field(
        default=None, sa_column=Column("user_id", Integer, primary_key=True)
    )
    # Microsoft email address (the user's real business identifier)
    mail: Optional[str] = Field(default=None, sa_column=Column("mail", String))
