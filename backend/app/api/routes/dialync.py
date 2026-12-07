from fastapi import APIRouter, Depends, HTTPException

from app.auth.dependencies import CurrentPrincipal, require_permissions
from app.auth.permissions import Permission
from app.api.deps import DialyncServiceDep
from app.schemas.dialync import (
    DialyncConnectIn,
    DialyncConnectionOut,
)
from app.services.dialync.client import DialyncAPIError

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
):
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
):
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
):
    await service.disconnect(principal.company_id)
    return await service.status(principal.company_id)