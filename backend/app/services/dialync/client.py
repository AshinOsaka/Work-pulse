from __future__ import annotations

from typing import Any
from uuid import UUID

import httpx


class DialyncAPIError(Exception):
    def __init__(self, message: str, status_code: int | None = None):
        self.status_code = status_code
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
                return response.json()

        except httpx.HTTPStatusError as exc:
            raise DialyncAPIError(
                "Dialync rejected the request.",
                exc.response.status_code,
            ) from exc
        except httpx.RequestError as exc:
            raise DialyncAPIError(
                "Unable to connect to Dialync."
            ) from exc

    async def list_agents(self) -> list[dict[str, Any]]:
        result = await self._get("/integrations/agents")
        if not isinstance(result, list):
            raise DialyncAPIError("Invalid agents response from Dialync.")
        return result

    async def list_calls(
        self,
        date_from: str,
        date_to: str,
        page: int = 1,
        page_size: int = 200,
    ) -> dict[str, Any]:
        result = await self._get(
            "/integrations/calls",
            params={
                "date_from": date_from,
                "date_to": date_to,
                "page": page,
                "page_size": page_size,
            },
        )

        if not isinstance(result, dict) or not isinstance(result.get("items"), list):
            raise DialyncAPIError("Invalid calls response from Dialync.")

        return result

    async def get_call(self, call_id: UUID) -> dict[str, Any]:
        result = await self._get(f"/integrations/calls/{call_id}")

        if not isinstance(result, dict):
            raise DialyncAPIError("Invalid call response from Dialync.")

        return result