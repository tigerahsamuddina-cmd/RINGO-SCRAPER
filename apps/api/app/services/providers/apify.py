from __future__ import annotations

from urllib.parse import quote, urlsplit
import json
import math
import re

import httpx

from app.core.config import settings

API_URL = "https://api.apify.com/v2/users/me"


class ApifyProviderError(RuntimeError):
    def __init__(self, status_code: int | None, message: str):
        super().__init__(message)
        self.status_code = status_code


TOKEN_HELP = (
    "Apify rejected APIFY_API_TOKEN. In Railway open ringo-api, Variables, paste the full "
    "Personal API token from Apify Console (Settings, API & Integrations, use the copy button), then redeploy."
)


def apify_http_status(exc: "ApifyProviderError") -> int:
    """HTTP status RINGO returns for an Apify failure.

    Never 401/403: the web app treats those as an expired RINGO session and signs the user
    out. A bad Apify token is a configuration problem, reported as 502 with a clear message.
    """
    if exc.status_code is None or exc.status_code == 429:
        return 503
    if exc.status_code == 404:
        return 404
    return 502


def _start_error_message(response, status: int, actor_id: str, messages: dict) -> str:
    """Explain an Apify start refusal in plain words, using Apify's own error type when present."""
    base = messages.get(status, f"Apify Actor start failed (HTTP {status}).")
    try:
        error = response.json().get("error") or {}
    except (ValueError, AttributeError):
        error = {}
    if not isinstance(error, dict):
        error = {}
    error_type = str(error.get("type") or "")
    if error_type == "full-permission-actor-not-approved":
        data = error.get("data") if isinstance(error.get("data"), dict) else {}
        url = str(data.get("approvalUrl") or "")
        try:
            safe = urlsplit(url).scheme == "https" and urlsplit(url).hostname == "console.apify.com"
        except ValueError:
            safe = False
        if not safe:
            url = f"https://console.apify.com/actors/{actor_id}?approvePermissions=true"
        return (
            "This Actor needs Full permissions, so Apify wants you to approve it once. "
            f"Open {url} , press Approve, then press Run now again."
        )
    detail = str(error.get("message") or "").strip()
    token = (settings.apify_api_token or "").strip()
    if token:
        detail = detail.replace(token, "***")
    if detail and status in {400, 402, 403, 404, 422}:
        return f"{base} Apify says: {detail[:300]}"
    return base


class ApifyProvider:
    """Apify account, Store, Actor lifecycle and dataset adapter. Actor starts are worker-gated."""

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
                        401: TOKEN_HELP,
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

    def account_limits(self) -> dict:
        """Read account-wide Apify usage and quotas. This endpoint never changes billing settings."""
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
                response = client.get("https://api.apify.com/v2/users/me/limits")
                if response.status_code >= 400:
                    status = response.status_code
                    messages = {
                        401: TOKEN_HELP,
                        403: "Apify denied access to account limits.",
                        429: "Apify rate limit reached. Try again later.",
                    }
                    raise ApifyProviderError(
                        status,
                        messages.get(status, f"Apify usage lookup failed (HTTP {status})."),
                    )
                payload = response.json()
        except ApifyProviderError:
            raise
        except httpx.TimeoutException:
            raise ApifyProviderError(None, "Apify account usage lookup timed out.")
        except httpx.RequestError:
            raise ApifyProviderError(None, "Could not connect to Apify account limits.")
        except ValueError:
            raise ApifyProviderError(None, "Apify returned an invalid account-limits response.")

        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, dict):
            raise ApifyProviderError(None, "Apify returned an unexpected account-limits response.")

        if not isinstance(data.get("limits"), dict) or not isinstance(data.get("current"), dict):
            raise ApifyProviderError(None, "Apify returned incomplete account usage or limits data.")
        raw_limits = data["limits"]
        raw_current = data["current"]
        raw_cycle = data.get("monthlyUsageCycle") if isinstance(data.get("monthlyUsageCycle"), dict) else {}

        def safe_number(value):
            if value is None or isinstance(value, bool):
                return None
            try:
                number = float(value)
            except (TypeError, ValueError, OverflowError):
                return None
            if not math.isfinite(number) or number < 0:
                return None
            return int(number) if number.is_integer() else number

        limit_fields = {
            "monthly_usage_usd": "maxMonthlyUsageUsd",
            "monthly_actor_compute_units": "maxMonthlyActorComputeUnits",
            "monthly_external_data_transfer_gbytes": "maxMonthlyExternalDataTransferGbytes",
            "monthly_proxy_serps": "maxMonthlyProxySerps",
            "monthly_residential_proxy_gbytes": "maxMonthlyResidentialProxyGbytes",
            "actor_memory_gbytes": "maxActorMemoryGbytes",
            "actor_count": "maxActorCount",
            "actor_task_count": "maxActorTaskCount",
            "concurrent_actor_jobs": "maxConcurrentActorJobs",
            "team_account_seat_count": "maxTeamAccountSeatCount",
            "data_retention_days": "dataRetentionDays",
            "schedule_count": "maxScheduleCount",
        }
        current_fields = {
            "monthly_usage_usd": "monthlyUsageUsd",
            "monthly_actor_compute_units": "monthlyActorComputeUnits",
            "monthly_external_data_transfer_gbytes": "monthlyExternalDataTransferGbytes",
            "monthly_proxy_serps": "monthlyProxySerps",
            "monthly_residential_proxy_gbytes": "monthlyResidentialProxyGbytes",
            "actor_memory_gbytes": "actorMemoryGbytes",
            "actor_count": "actorCount",
            "actor_task_count": "actorTaskCount",
            "active_actor_job_count": "activeActorJobCount",
            "team_account_seat_count": "teamAccountSeatCount",
            "schedule_count": "scheduleCount",
        }
        limits = {
            key: safe_number(raw_limits.get(value))
            for key, value in limit_fields.items()
        }
        current = {
            key: safe_number(raw_current.get(value))
            for key, value in current_fields.items()
        }

        monthly_limit = limits["monthly_usage_usd"]
        monthly_used = current["monthly_usage_usd"]
        remaining = (
            max(0, monthly_limit - monthly_used)
            if monthly_limit is not None and monthly_used is not None
            else None
        )
        usage_percent = (
            round((monthly_used / monthly_limit) * 100, 2)
            if monthly_limit and monthly_used is not None and monthly_limit > 0
            else None
        )

        return {
            "usage_cycle": {
                "start_at": str(raw_cycle.get("startAt") or "")[:40] or None,
                "end_at": str(raw_cycle.get("endAt") or "")[:40] or None,
            },
            "limits": limits,
            "current": current,
            "remaining_monthly_usage_usd": remaining,
            "monthly_usage_percent": usage_percent,
            "currency": "USD",
        }

    def store_search(
        self,
        search: str = "",
        limit: int = 20,
        sort_by: str = "popularity",
        free_only: bool = False,
    ) -> dict:
        """Search public Apify Store listings. This is catalog-only and never runs an Actor."""
        sort_options = {"relevance", "popularity", "newest", "lastUpdate"}
        selected_sort = sort_by if sort_by in sort_options else "popularity"
        bounded = max(1, min(int(limit), 25))
        params = {
            "limit": bounded,
            "offset": 0,
            "responseFormat": "full",
            # Keep Apify's default safety filtering; never request unrunnable Actors.
            "includeUnrunnableActors": "false",
        }
        query = str(search or "").strip()[:120]
        if query:
            params["search"] = query
        if free_only:
            params["pricingModel"] = "FREE"

        headers = {"Accept": "application/json"}
        token = (settings.apify_api_token or "").strip()
        if token:
            headers["Authorization"] = f"Bearer {token}"

        try:
            with httpx.Client(
                timeout=settings.apify_timeout_seconds,
                headers=headers,
                follow_redirects=False,
            ) as client:
                response = client.get("https://api.apify.com/v2/store", params=params)
                if response.status_code >= 400:
                    status = response.status_code
                    messages = {
                        401: TOKEN_HELP,
                        403: "Apify denied access to the Store catalog.",
                        429: "Apify Store rate limit reached. Try again later.",
                    }
                    raise ApifyProviderError(
                        status,
                        messages.get(status, f"Apify Store search failed (HTTP {status})."),
                    )
                payload = response.json()
        except ApifyProviderError:
            raise
        except httpx.TimeoutException:
            raise ApifyProviderError(None, "Apify Store search timed out.")
        except httpx.RequestError:
            raise ApifyProviderError(None, "Could not connect to Apify Store.")
        except ValueError:
            raise ApifyProviderError(None, "Apify Store returned an invalid response.")

        data = payload.get("data") if isinstance(payload, dict) else None
        items = data.get("items") if isinstance(data, dict) else None
        if not isinstance(items, list):
            raise ApifyProviderError(None, "Apify Store returned an unexpected response.")

        actors = []
        for item in items[:bounded]:
            if not isinstance(item, dict) or not item.get("id"):
                continue
            pricing = item.get("currentPricingInfo")
            pricing_model = (
                str(pricing.get("pricingModel") or "UNKNOWN").upper()
                if isinstance(pricing, dict) else "UNKNOWN"
            )
            stats = item.get("stats") if isinstance(item.get("stats"), dict) else {}
            categories = item.get("categories") if isinstance(item.get("categories"), list) else []
            url = str(item.get("url") or "").strip()
            try:
                parsed_url = urlsplit(url)
                safe_url = parsed_url.scheme == "https" and parsed_url.hostname in {"apify.com", "www.apify.com"}
            except ValueError:
                safe_url = False
            if not safe_url:
                username = str(item.get("username") or "").strip()
                name = str(item.get("name") or "").strip()
                url = f"https://apify.com/{username}/{name}" if username and name else "https://apify.com/store"
            try:
                total_runs = max(0, int(stats.get("totalRuns") or 0))
            except (TypeError, ValueError):
                total_runs = 0
            try:
                review_count = max(0, int(stats.get("actorReviewCount") or 0))
            except (TypeError, ValueError):
                review_count = 0
            try:
                rating = float(stats.get("actorReviewRating")) if stats.get("actorReviewRating") is not None else None
            except (TypeError, ValueError):
                rating = None
            actors.append({
                "id": str(item["id"]),
                "title": str(item.get("title") or item.get("name") or "Untitled Actor")[:180],
                "name": str(item.get("name") or "")[:120],
                "username": str(item.get("username") or "")[:120],
                "description": str(item.get("description") or "")[:700],
                "url": url,
                "categories": [str(value)[:60] for value in categories[:8] if isinstance(value, str)],
                "pricing_model": pricing_model,
                "total_runs": total_runs,
                "total_users": max(0, int(stats.get("totalUsers") or 0)) if str(stats.get("totalUsers") or "0").isdigit() else 0,
                "modified_at": str(item.get("modifiedAt") or item.get("modified_at") or ""),
                "rating": rating,
                "review_count": review_count,
            })

        # Apify Store search moved to a relevance-first backend in November 2026.
        # Sort the single returned page locally instead of relying on sortBy.
        if selected_sort == "popularity":
            actors.sort(key=lambda actor: (actor["total_users"], actor["review_count"], actor["rating"] or 0), reverse=True)
        elif selected_sort in {"newest", "lastUpdate"}:
            actors.sort(key=lambda actor: actor["modified_at"], reverse=True)

        try:
            total = max(0, int(data.get("total") or len(actors)))
        except (TypeError, ValueError):
            total = len(actors)
        return {"total": total, "actors": actors, "sort_by": selected_sort, "free_only": free_only}


    def actor_run_info(self, run_id: str) -> dict:
        """Read one known Apify run using the configured owner token; never starts or modifies a run."""
        normalized_id = str(run_id or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9_-]{5,120}", normalized_id):
            raise ApifyProviderError(None, "Invalid Apify run ID format.")

        token = (settings.apify_api_token or "").strip()
        if not token:
            raise ApifyProviderError(None, "Apify API token is not configured.")

        endpoint = f"https://api.apify.com/v2/actor-runs/{quote(normalized_id, safe='')}"
        try:
            with httpx.Client(
                timeout=settings.apify_timeout_seconds,
                headers={
                    "Authorization": f"Bearer {token}",
                    "Accept": "application/json",
                },
                follow_redirects=False,
            ) as client:
                response = client.get(endpoint, params={"waitForFinish": 0})
                if response.status_code >= 400:
                    status = response.status_code
                    messages = {
                        401: TOKEN_HELP,
                        403: "Apify denied access to this run.",
                        404: "Apify could not find this run.",
                        429: "Apify rate limit reached. Try again later.",
                    }
                    raise ApifyProviderError(
                        status,
                        messages.get(status, f"Apify run lookup failed (HTTP {status})."),
                    )
                payload = response.json()
        except ApifyProviderError:
            raise
        except httpx.TimeoutException:
            raise ApifyProviderError(None, "Apify run status lookup timed out.")
        except httpx.RequestError:
            raise ApifyProviderError(None, "Could not connect to Apify run status.")
        except ValueError:
            raise ApifyProviderError(None, "Apify returned an invalid run response.")

        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, dict) or str(data.get("id") or "") != normalized_id:
            raise ApifyProviderError(None, "Apify returned an unexpected run response.")

        allowed_statuses = {
            "READY", "RUNNING", "SUCCEEDED", "FAILED",
            "TIMING-OUT", "TIMED-OUT", "ABORTING", "ABORTED",
        }
        status = str(data.get("status") or "").upper()
        if status not in allowed_statuses:
            raise ApifyProviderError(None, "Apify returned an unsupported run status.")

        def safe_number(value):
            if value is None or isinstance(value, bool):
                return None
            try:
                number = float(value)
            except (TypeError, ValueError, OverflowError):
                return None
            if not math.isfinite(number) or number < 0:
                return None
            return number

        stats = data.get("stats") if isinstance(data.get("stats"), dict) else {}
        options = data.get("options") if isinstance(data.get("options"), dict) else {}
        usage_total = safe_number(data.get("usageTotalUsd"))

        return {
            "run_id": normalized_id,
            "actor_id": str(data.get("actId") or "")[:180] or None,
            "status": status,
            "status_message": str(data.get("statusMessage") or "")[:500] or None,
            "started_at": str(data.get("startedAt") or "")[:40] or None,
            "finished_at": str(data.get("finishedAt") or "")[:40] or None,
            "usage_total_usd": usage_total,
            "run_time_seconds": safe_number(stats.get("runTimeSecs")),
            "dataset_id": str(data.get("defaultDatasetId") or "")[:100] or None,
            "max_items": safe_number(options.get("maxItems")),
            "max_total_charge_usd": safe_number(options.get("maxTotalChargeUsd")),
        }

    def actor_input_schema(self, actor_id: str) -> dict | None:
        """Fetch the public default-build input schema without running the Actor."""
        normalized_id = str(actor_id or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9_-]{5,80}(?:~[A-Za-z0-9_-]{1,100})?", normalized_id):
            raise ApifyProviderError(None, "Invalid Apify Actor ID format.")

        token = (settings.apify_api_token or "").strip()
        headers = {"Accept": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"

        endpoint = (
            "https://api.apify.com/v2/actors/"
            f"{quote(normalized_id, safe='~')}/builds/default"
        )
        try:
            with httpx.Client(
                timeout=settings.apify_timeout_seconds,
                headers=headers,
                follow_redirects=False,
            ) as client:
                response = client.get(endpoint)
                if response.status_code >= 400:
                    status = response.status_code
                    messages = {
                        401: TOKEN_HELP,
                        403: "Apify denied access to this Actor build.",
                        404: "Apify could not find a default build for this Actor.",
                        429: "Apify rate limit reached. Try again later.",
                    }
                    raise ApifyProviderError(
                        status,
                        messages.get(status, f"Apify input schema lookup failed (HTTP {status})."),
                    )
                payload = response.json()
        except ApifyProviderError:
            raise
        except httpx.TimeoutException:
            raise ApifyProviderError(None, "Apify input schema lookup timed out.")
        except httpx.RequestError:
            raise ApifyProviderError(None, "Could not connect to Apify.")
        except ValueError:
            raise ApifyProviderError(None, "Apify returned an invalid build response.")

        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, dict):
            raise ApifyProviderError(None, "Apify returned an unexpected build response.")

        definition = data.get("actorDefinition")
        schema = definition.get("input") if isinstance(definition, dict) else None
        # Older builds expose the schema through the deprecated inputSchema field.
        if not isinstance(schema, dict):
            legacy = data.get("inputSchema")
            if isinstance(legacy, str):
                try:
                    legacy = json.loads(legacy)
                except (TypeError, ValueError):
                    legacy = None
            schema = legacy if isinstance(legacy, dict) else None

        if schema is None:
            return None
        if schema.get("type") != "object" or not isinstance(schema.get("properties", {}), dict):
            raise ApifyProviderError(None, "The Actor published an unsupported input schema.")
        if len(json.dumps(schema, ensure_ascii=False).encode("utf-8")) > 500_000:
            raise ApifyProviderError(None, "The Actor input schema exceeds Apify's supported size.")

        def sanitize_field(field: dict, depth: int = 0) -> dict:
            if depth > 8:
                raise ApifyProviderError(None, "The Actor input schema is nested too deeply.")
            allowed = {
                "title", "description", "type", "default", "prefill", "example",
                "editor", "enum", "enumTitles", "minimum", "maximum", "minLength",
                "maxLength", "minItems", "maxItems", "pattern", "items",
                "properties", "required", "additionalProperties", "sectionCaption",
                "sectionDescription", "isSecret", "nullable", "format", "uniqueItems",
            }
            clean = {key: value for key, value in field.items() if key in allowed}
            if clean.get("isSecret") is True:
                clean.pop("default", None)
                clean.pop("prefill", None)
                clean.pop("example", None)
            nested = clean.get("properties")
            if isinstance(nested, dict):
                clean["properties"] = {
                    str(key)[:100]: sanitize_field(value, depth + 1)
                    for key, value in list(nested.items())[:100]
                    if isinstance(value, dict)
                }
            items = clean.get("items")
            if isinstance(items, dict):
                clean["items"] = sanitize_field(items, depth + 1)
            return clean

        properties = schema.get("properties") or {}
        if len(properties) > 150:
            raise ApifyProviderError(None, "The Actor input schema has too many fields.")
        safe_schema = {
            key: schema[key]
            for key in ("title", "description", "type", "schemaVersion", "required", "additionalProperties")
            if key in schema
        }
        safe_schema["properties"] = {
            str(key)[:100]: sanitize_field(value)
            for key, value in properties.items()
            if isinstance(value, dict)
        }
        return safe_schema


    def start_actor(
        self,
        actor_id: str,
        input_config: dict,
        timeout_seconds: int,
        memory_mb: int,
        max_items: int,
        max_total_charge_usd: float,
    ) -> dict:
        """Start one explicitly approved Actor with all RINGO resource ceilings applied."""
        normalized_id = str(actor_id or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9_-]{5,80}(?:~[A-Za-z0-9_-]{1,100})?", normalized_id):
            raise ApifyProviderError(None, "Invalid Apify Actor ID format.")
        if not isinstance(input_config, dict):
            raise ApifyProviderError(None, "Actor input must be a JSON object.")
        if not (60 <= int(timeout_seconds) <= 3600):
            raise ApifyProviderError(None, "Actor runtime limit is outside the allowed range.")
        if not (128 <= int(memory_mb) <= 32768) or (int(memory_mb) & (int(memory_mb) - 1)):
            raise ApifyProviderError(None, "Actor memory must be a supported power of two.")
        if not (1 <= int(max_items) <= 10000):
            raise ApifyProviderError(None, "Actor dataset item billing limit is outside the allowed range.")
        try:
            charge_cap = float(max_total_charge_usd)
        except (TypeError, ValueError, OverflowError):
            raise ApifyProviderError(None, "Actor total-cost ceiling is invalid.")
        if not math.isfinite(charge_cap) or charge_cap <= 0 or charge_cap > 250:
            raise ApifyProviderError(None, "Actor total-cost ceiling must be between $0.01 and $250.")

        token = (settings.apify_api_token or "").strip()
        if not token:
            raise ApifyProviderError(None, "Apify API token is not configured.")
        endpoint = f"https://api.apify.com/v2/actors/{quote(normalized_id, safe='~')}/runs"
        params = {
            "timeout": int(timeout_seconds),
            "memory": int(memory_mb),
            "maxItems": int(max_items),
            "maxTotalChargeUsd": f"{charge_cap:.6f}",
            "restartOnError": "false",
            "waitForFinish": 0,
        }
        try:
            with httpx.Client(
                timeout=settings.apify_timeout_seconds,
                headers={
                    "Authorization": f"Bearer {token}",
                    "Accept": "application/json",
                    "Content-Type": "application/json",
                },
                follow_redirects=False,
            ) as client:
                response = client.post(endpoint, params=params, json=input_config)
                if response.status_code >= 400:
                    status = response.status_code
                    messages = {
                        400: "Apify rejected the Actor input or execution options.",
                        401: TOKEN_HELP,
                        402: "Your Apify account does not have enough credit to start this Actor.",
                        403: "Apify denied permission to run this Actor.",
                        404: "Apify could not find this Actor.",
                        422: "Apify could not validate the Actor run request.",
                        429: "Apify rate limit reached before the Actor could be started.",
                    }
                    raise ApifyProviderError(
                        status,
                        _start_error_message(response, status, actor_id, messages),
                    )
                payload = response.json()
        except ApifyProviderError:
            raise
        except httpx.TimeoutException:
            # The request may have reached Apify. The caller must keep the durable
            # STARTING state for manual reconciliation and must never auto-retry it.
            raise ApifyProviderError(None, "Apify Actor start timed out; execution outcome is uncertain.")
        except httpx.RequestError:
            raise ApifyProviderError(None, "Apify Actor start connection failed; execution outcome is uncertain.")
        except ValueError:
            raise ApifyProviderError(None, "Apify returned an invalid Actor start response.")

        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, dict):
            raise ApifyProviderError(None, "Apify returned an unexpected Actor start response.")
        run_id = str(data.get("id") or "").strip()
        returned_actor_id = str(data.get("actId") or "").strip()
        status = str(data.get("status") or "").upper()
        if not re.fullmatch(r"[A-Za-z0-9_-]{5,120}", run_id):
            raise ApifyProviderError(None, "Apify did not return a valid run ID; execution outcome is uncertain.")
        if not returned_actor_id or status not in {
            "READY", "RUNNING", "SUCCEEDED", "FAILED", "TIMING-OUT",
            "TIMED-OUT", "ABORTING", "ABORTED",
        }:
            raise ApifyProviderError(None, "Apify returned incomplete run details; execution outcome is uncertain.")
        return {
            "run_id": run_id,
            "actor_id": returned_actor_id,
            "status": status,
            "dataset_id": str(data.get("defaultDatasetId") or "")[:100] or None,
            "started_at": str(data.get("startedAt") or "")[:40] or None,
        }

    def abort_actor_run(self, run_id: str) -> dict:
        """Abort a tracked Actor run. This method never targets untracked runs."""
        normalized_id = str(run_id or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9_-]{5,120}", normalized_id):
            raise ApifyProviderError(None, "Invalid Apify run ID format.")
        token = (settings.apify_api_token or "").strip()
        if not token:
            raise ApifyProviderError(None, "Apify API token is not configured.")
        endpoint = f"https://api.apify.com/v2/actor-runs/{quote(normalized_id, safe='')}/abort"
        try:
            with httpx.Client(
                timeout=settings.apify_timeout_seconds,
                headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
                follow_redirects=False,
            ) as client:
                response = client.post(endpoint, params={"gracefully": "false"})
                if response.status_code >= 400:
                    status = response.status_code
                    message = {
                        401: TOKEN_HELP,
                        403: "Apify denied permission to abort this run.",
                        404: "Apify could not find this run.",
                        429: "Apify rate limit reached while aborting the run.",
                    }.get(status, f"Apify run abort failed (HTTP {status}).")
                    raise ApifyProviderError(status, message)
                payload = response.json()
        except ApifyProviderError:
            raise
        except httpx.TimeoutException:
            raise ApifyProviderError(None, "Apify run abort timed out.")
        except httpx.RequestError:
            raise ApifyProviderError(None, "Could not connect to Apify run abort.")
        except ValueError:
            raise ApifyProviderError(None, "Apify returned an invalid abort response.")
        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, dict) or str(data.get("id") or "") != normalized_id:
            raise ApifyProviderError(None, "Apify returned an unexpected abort response.")
        status = str(data.get("status") or "").upper()
        if status not in {
            "READY", "RUNNING", "SUCCEEDED", "FAILED", "TIMING-OUT",
            "TIMED-OUT", "ABORTING", "ABORTED",
        }:
            raise ApifyProviderError(None, "Apify returned an unsupported abort status.")
        return {"run_id": normalized_id, "status": status}

    def dataset_items(self, dataset_id: str, limit: int = 250, offset: int = 0) -> list[dict]:
        """Read a bounded page from a dataset belonging to a tracked Actor run."""
        normalized_id = str(dataset_id or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9_-]{5,100}", normalized_id):
            raise ApifyProviderError(None, "Invalid Apify dataset ID format.")
        bounded = max(1, min(int(limit), 1000))
        try:
            selected_offset = max(0, min(int(offset), 1_000_000))
        except (TypeError, ValueError, OverflowError):
            raise ApifyProviderError(None, "Invalid Apify dataset offset.")
        token = (settings.apify_api_token or "").strip()
        if not token:
            raise ApifyProviderError(None, "Apify API token is not configured.")
        endpoint = f"https://api.apify.com/v2/datasets/{quote(normalized_id, safe='')}/items"
        try:
            with httpx.Client(
                timeout=settings.apify_timeout_seconds,
                headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
                follow_redirects=False,
            ) as client:
                response = client.get(endpoint, params={"format": "json", "limit": bounded, "offset": selected_offset, "clean": "true"})
                if response.status_code >= 400:
                    status = response.status_code
                    message = {
                        401: TOKEN_HELP,
                        403: "Apify denied access to this dataset.",
                        404: "Apify could not find the run dataset.",
                        429: "Apify rate limit reached while reading the dataset.",
                    }.get(status, f"Apify dataset read failed (HTTP {status}).")
                    raise ApifyProviderError(status, message)
                payload = response.json()
        except ApifyProviderError:
            raise
        except httpx.TimeoutException:
            raise ApifyProviderError(None, "Apify dataset lookup timed out.")
        except httpx.RequestError:
            raise ApifyProviderError(None, "Could not connect to the Apify dataset.")
        except ValueError:
            raise ApifyProviderError(None, "Apify returned an invalid dataset response.")
        if not isinstance(payload, list):
            raise ApifyProviderError(None, "Apify returned an unexpected dataset response.")
        return [item for item in payload[:bounded] if isinstance(item, dict)]
