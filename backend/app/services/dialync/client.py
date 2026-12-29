from __future__ import annotations

from collections.abc import Sequence
from typing import Any
from uuid import UUID

import httpx

#: Short reasons a Dialync request failed. Safe to store and show: never a response body, never the key.
INVALID_RESPONSE = "invalid_response"


def _reason(status_code: int | None) -> str:
    if status_code in (401, 403):
        return "unauthorized"
    if status_code == 404:
        return "not_found"  # usually DIALYNC_API_URL with a path, or an address that isn't Dialync's API
    if status_code == 429:
        return "rate_limited"
    if status_code is None or status_code >= 500:
        return "unavailable"
    return "rejected"


class DialyncAPIError(Exception):
    def __init__(self, message: str, status_code: int | None = None, code: str | None = None):
        self.status_code = status_code
        #: unauthorized, not_found, rate_limited, unavailable, rejected or invalid_response.
        self.code = code or _reason(status_code)
        super().__init__(message)


class DialyncClient:
    def __init__(
        self,
        base_url: str,
        api_key: str,
        timeout: float = 15,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self.base_url = base_url.rstrip("/")
        self.headers = {"X-API-Key": api_key}
        self.timeout = timeout
        self._transport = transport  # tests pass httpx.MockTransport

    async def _get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        try:
            async with httpx.AsyncClient(
                base_url=self.base_url,
                headers=self.headers,
                timeout=self.timeout,
                transport=self._transport,
            ) as client:
                response = await client.get(path, params=params)
                response.raise_for_status()

        except httpx.HTTPStatusError as exc:
            raise DialyncAPIError(
                "Dialync rejected the request.",
                exc.response.status_code,
            ) from exc
        except httpx.RequestError as exc:
            raise DialyncAPIError(
                "Unable to connect to Dialync."
            ) from exc

        try:
            return response.json()
        except ValueError as exc:  # a success page that isn't JSON: the address isn't Dialync's API
            raise DialyncAPIError(
                "Dialync's reply wasn't JSON.", response.status_code, INVALID_RESPONSE
            ) from exc

    async def list_agents(self) -> list[dict[str, Any]]:
        result = await self._get("/integrations/agents")
        if not isinstance(result, list):
            raise DialyncAPIError("Invalid agents response from Dialync.", code=INVALID_RESPONSE)
        return result

    async def list_calls(
        self,
        date_from: str,
        date_to: str,
        page: int = 1,
        page_size: int = 200,
        agent_ids: Sequence[str] | None = None,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {
            "date_from": date_from,
            "date_to": date_to,
            "page": page,
            "page_size": page_size,
        }
        if agent_ids:  # only these agents' calls (at most 200 ids per request)
            params["agent_ids"] = ",".join(agent_ids)
        result = await self._get("/integrations/calls", params=params)

        if not isinstance(result, dict) or not isinstance(result.get("items"), list):
            raise DialyncAPIError("Invalid calls response from Dialync.", code=INVALID_RESPONSE)

        return result

    async def get_call(self, call_id: UUID) -> dict[str, Any]:
        result = await self._get(f"/integrations/calls/{call_id}")

        if not isinstance(result, dict):
            raise DialyncAPIError("Invalid call response from Dialync.", code=INVALID_RESPONSE)

        return result