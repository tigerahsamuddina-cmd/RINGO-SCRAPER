"""Settings management API routes.

Allows listing and updating all API keys and config values stored in the
app_settings table. Secret values are masked in list responses.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.db.session import get_db
from app.services.settings_service import (
    apply_db_settings,
    list_settings_for_api,
    upsert_setting,
    SETTING_KEYS,
)
from app.services.auth import get_current_user

router = APIRouter(tags=["settings"])


class SettingUpdate(BaseModel):
    key: str
    value: str


class SettingBulkUpdate(BaseModel):
    settings: list[SettingUpdate]


@router.get("/list", dependencies=[Depends(get_current_user)])
def list_settings(db: Session = Depends(get_db)):
    """List all manageable settings with masked values and source info."""
    items = list_settings_for_api(db)
    total = len(items)
    configured = sum(1 for item in items if item["is_set"])
    from_db = sum(1 for item in items if item["source"] == "database")
    from_env = sum(1 for item in items if item["source"] == "environment")
    return {
        "settings": items,
        "summary": {
            "total": total,
            "configured": configured,
            "from_database": from_db,
            "from_environment": from_env,
        },
        "note": (
            "Secret values are masked (first 4 and last 4 characters). "
            "To update a setting, send the key and the new value. "
            "Database values take precedence over environment variables."
        ),
    }


@router.put("/update", dependencies=[Depends(get_current_user)])
def update_setting(
    payload: SettingUpdate,
    db: Session = Depends(get_db),
):
    """Update a single setting. Empty value clears it."""
    key = payload.key.strip().upper()
    if key not in SETTING_KEYS:
        raise HTTPException(status_code=422, detail=f"Unknown setting key: {key}")

    upsert_setting(db, key, payload.value.strip())
    apply_db_settings(db)

    # Return the updated setting info
    from app.services.settings_service import get_setting_value
    value, is_secret = get_setting_value(db, key)
    from app.services.settings_service import _mask
    display = _mask(value) if is_secret else value

    return {
        "key": key,
        "value": display,
        "is_secret": is_secret,
        "source": "database",
        "is_set": bool(value),
        "message": f"Setting '{key}' saved to database.",
    }


@router.put("/bulk-update", dependencies=[Depends(get_current_user)])
def bulk_update_settings(
    payload: SettingBulkUpdate,
    db: Session = Depends(get_db),
):
    """Update multiple settings at once."""
    updated = []
    errors = []
    for item in payload.settings:
        key = item.key.strip().upper()
        if key not in SETTING_KEYS:
            errors.append(f"Unknown key: {item.key}")
            continue
        upsert_setting(db, key, item.value.strip())
        updated.append(key)

    apply_db_settings(db)
    return {
        "updated": updated,
        "errors": errors,
        "count": len(updated),
        "message": f"{len(updated)} setting(s) updated in database.",
    }


@router.get("/descriptors", dependencies=[Depends(get_current_user)])
def get_descriptors():
    """Return metadata for all manageable settings (no values)."""
    from app.services.settings_service import get_setting_descriptors
    return {"descriptors": get_setting_descriptors()}
