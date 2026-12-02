"""Pydantic request/response models for `notifications`. See docs/specs/notifications.md."""

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict

from app.features.notifications.models import NotificationKind


class DashboardNotificationRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    kind: NotificationKind
    template: str
    subject: str | None
    message: str
    order_id: uuid.UUID | None
    incident_id: uuid.UUID | None
    read_at: datetime | None
    created_at: datetime
