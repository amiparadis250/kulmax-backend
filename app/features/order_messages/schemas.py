import uuid
from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, StringConstraints


class MessageIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    body: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]


class MessageOpsOut(BaseModel):
    id: uuid.UUID
    order_id: uuid.UUID
    sender_type: Literal["client", "staff"]
    sender_name: str
    sender_staff_id: uuid.UUID | None
    sender_client_id: uuid.UUID | None
    body: str
    read_by_client_at: datetime | None
    read_by_staff_at: datetime | None
    created_at: datetime


class MessageClientOut(BaseModel):
    id: uuid.UUID
    sender_type: Literal["client", "staff"]
    sender_name: str
    body: str
    read: bool
    created_at: datetime
