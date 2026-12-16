"""Server-side application settings persisted in the ``app_settings`` table."""

from __future__ import annotations

import json

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import AppSetting
from ..schemas import ServerSettings, ServerSettingsUpdate


def get_server_settings(session: Session, defaults: ServerSettings | None = None) -> ServerSettings:
    values = (defaults or ServerSettings()).model_dump()
    for row in session.scalars(select(AppSetting)):
        if row.key in values:
            try:
                values[row.key] = json.loads(row.value)
            except json.JSONDecodeError:  # pragma: no cover - corrupted row
                continue
    return ServerSettings.model_validate(values)


def update_server_settings(
    session: Session, update: ServerSettingsUpdate, defaults: ServerSettings | None = None
) -> ServerSettings:
    current = get_server_settings(session, defaults).model_dump()
    changes = update.model_dump(exclude_none=True)
    merged = ServerSettings.model_validate({**current, **changes})  # validates combined values
    for key in changes:
        row = session.get(AppSetting, key)
        encoded = json.dumps(getattr(merged, key))
        if row is None:
            session.add(AppSetting(key=key, value=encoded))
        else:
            row.value = encoded
    session.flush()
    return merged
