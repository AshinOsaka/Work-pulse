from datetime import date
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query

from app.api.deps import DialyncCallServiceDep, DialyncServiceDep
from app.auth.dependencies import CurrentPrincipal, require_permissions
from app.auth.permissions import Permission
from app.schemas.common import ObjectIdStr, Page
from app.schemas.dialync import (
    DialyncCallOut,
    DialyncCallSummaryOut,
    DialyncConnectIn,
    DialyncConnectionOut,
    DialyncEmployeeStateOut,
)
from app.services.dialync.client import DialyncAPIError

#: A call type or outcome as Dialync sends it (lower case, e.g. incoming, outgoing, missed, unanswered).
_CALL_VALUE = r"^[a-z0-9_-]{1,32}$"

router = APIRouter(
    prefix="/integrations/dialync",
    tags=["dialync"],
)


@router.get(
    "",
    response_model=DialyncConnectionOut,
    dependencies=[Depends(require_permissions(Permission.POLICY_MANAGE))],
)
async def connection_status(
    principal: CurrentPrincipal,
    service: DialyncServiceDep,
) -> dict[str, Any]:
    return await service.status(principal.company_id)


@router.put(
    "",
    response_model=DialyncConnectionOut,
    dependencies=[Depends(require_permissions(Permission.POLICY_MANAGE))],
)
async def connect_dialync(
    payload: DialyncConnectIn,
    principal: CurrentPrincipal,
    service: DialyncServiceDep,
) -> dict[str, Any]:
    try:
        await service.connect(principal.company_id, payload.api_key)
        return await service.status(principal.company_id)
    except DialyncAPIError as exc:
        raise HTTPException(
            status_code=502,
            detail="Could not connect to Dialync. Check the API key and service.",
        ) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.delete(
    "",
    response_model=DialyncConnectionOut,
    dependencies=[Depends(require_permissions(Permission.POLICY_MANAGE))],
)
async def disconnect_dialync(
    principal: CurrentPrincipal,
    service: DialyncServiceDep,
) -> dict[str, Any]:
    await service.disconnect(principal.company_id)
    return await service.status(principal.company_id)


# --- Synced calls: scoped like every employee read (admins: workspace; managers and leads: their people;
# employees: themselves). Only calls matched to an employee are returned.


@router.get(
    "/calls",
    response_model=Page[DialyncCallOut],
    summary="Synced Dialync calls of employees in scope (newest first)",
)
async def list_dialync_calls(
    principal: CurrentPrincipal,
    service: DialyncCallServiceDep,
    employee_id: Annotated[ObjectIdStr | None, Query()] = None,
    date_from: Annotated[date | None, Query(description="Inclusive, workspace timezone")] = None,
    date_to: Annotated[date | None, Query(description="Inclusive, workspace timezone")] = None,
    call_type: Annotated[str | None, Query(pattern=_CALL_VALUE)] = None,
    outcome: Annotated[str | None, Query(pattern=_CALL_VALUE)] = None,
    page: Annotated[int, Query(ge=1, le=10_000)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 25,
) -> Page[DialyncCallOut]:
    return await service.list_calls(
        principal,
        employee_id=employee_id,
        date_from=date_from,
        date_to=date_to,
        call_type=call_type,
        outcome=outcome,
        page=page,
        page_size=page_size,
    )


@router.get(
    "/calls/summary",
    response_model=DialyncCallSummaryOut,
    summary="Calls per employee and day: count, talk time, inbound, outbound, missed",
)
async def dialync_call_summary(
    principal: CurrentPrincipal,
    service: DialyncCallServiceDep,
    date_from: Annotated[date, Query(description="Inclusive, workspace timezone")],
    date_to: Annotated[date, Query(description="Inclusive, workspace timezone")],
    employee_id: Annotated[ObjectIdStr | None, Query()] = None,
) -> DialyncCallSummaryOut:
    return await service.summary(principal, employee_id=employee_id, date_from=date_from, date_to=date_to)


@router.get(
    "/employees/{employee_id}",
    response_model=DialyncEmployeeStateOut,
    summary="An employee's Dialync state: no_code, connected or not_connected",
)
async def dialync_employee_state(
    employee_id: str, principal: CurrentPrincipal, service: DialyncCallServiceDep
) -> DialyncEmployeeStateOut:
    return await service.employee_state(principal, employee_id)
