from __future__ import annotations

import httpx

from app.core.config import settings

API_URL = "https://api.apify.com/v2/users/me"


class ApifyProviderError(RuntimeError):
    def __init__(self, status_code: int | None, message: str):
        super().__init__(message)
        self.status_code = status_code


class ApifyProvider:
    """Read-only Apify account adapter. This class never starts an Actor run."""

    name = "Apify"
    endpoint = API_URL

    def account_info(self) -> dict:
        token = (settings.apify_api_token or "").strip()
        if not token:
            raise ApifyProviderError(None, "Apify API token is not configured.")
        try:
            with httpx.Client(
                timeout=settings.apify_timeout_seconds,
                headers={
                    "Authorization": f"Bearer {token}",
                    "Accept": "application/json",
                },
                follow_redirects=False,
            ) as client:
                response = client.get(self.endpoint)
                if response.status_code >= 400:
                    status = response.status_code
                    messages = {
                        401: "Apify rejected the API token.",
                        403: "Apify denied access for this token.",
                        429: "Apify rate limit reached. Try again later.",
                    }
                    raise ApifyProviderError(
                        status,
                        messages.get(status, f"Apify connection check failed (HTTP {status})."),
                    )
                payload = response.json()
        except ApifyProviderError:
            raise
        except httpx.TimeoutException:
            raise ApifyProviderError(None, "Apify connection check timed out.")
        except httpx.RequestError:
            raise ApifyProviderError(None, "Could not connect to Apify.")
        except ValueError:
            raise ApifyProviderError(None, "Apify returned an invalid response.")

        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, dict) or not data.get("id") or not data.get("username"):
            raise ApifyProviderError(None, "Apify returned an unexpected account response.")

        plan = data.get("plan") if isinstance(data.get("plan"), dict) else {}
        features = plan.get("enabledPlatformFeatures") if isinstance(plan, dict) else []
        return {
            "account_id": str(data["id"]),
            "username": str(data["username"]),
            "plan_name": str(plan.get("id") or "unknown"),
            "is_paying": bool(data.get("isPaying", False)),
            "actors_enabled": "ACTORS" in (features or []),
        }
