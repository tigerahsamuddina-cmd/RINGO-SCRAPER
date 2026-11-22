from fastapi import APIRouter, Depends
from importlib.util import find_spec
from app.core.config import settings
from app.services.auth import get_current_user

router = APIRouter(tags=["system"])


@router.get("/health")
def health():
    return {"status": "ok", "service": settings.app_name, "version": settings.app_version}


@router.get("/providers", dependencies=[Depends(get_current_user)])
def providers():
    return {
        "providers": [
            {"name": "Geoapify", "configured": bool(settings.geoapify_api_key), "required": False},
            {"name": "Foursquare Places", "configured": bool(settings.foursquare_api_key), "required": False},
            {"name": "GetProspect People Search", "configured": bool(settings.getprospect_api_key), "required": False},
            {"name": "OpenStreetMap / Overpass", "configured": True, "required": False},
            {"name": "Overture Maps Places", "configured": find_spec("duckdb") is not None, "required": False},
        ],
        "note": "Configured indicates credentials or required dependencies are available; it does not guarantee live provider availability. Overture Maps uses a public dataset and requires no API key.",
    }
