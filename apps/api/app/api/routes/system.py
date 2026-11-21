from fastapi import APIRouter
from app.core.config import settings

router = APIRouter(tags=["system"])


@router.get("/health")
def health():
    return {"status": "ok", "service": settings.app_name, "version": settings.app_version}


@router.get("/providers")
def providers():
    return {
        "providers": [
            {"name": "Geoapify", "configured": bool(settings.geoapify_api_key), "required": False},
            {"name": "Foursquare Places", "configured": bool(settings.foursquare_api_key), "required": False},
            {"name": "OpenStreetMap / Overpass", "configured": True, "required": False},
        ],
        "note": "Only providers configured with valid credentials or publicly available endpoints can return data.",
    }
