"""入场读数复核路由：按桥段/设备/区间定位读数，并办理复核转交。"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.schemas import ActionResult
from app.services import service_for
from app.services.raw_reading import RawReadingService

router = APIRouter(prefix="/api/review", tags=["入场读数复核"])


class HandoffPayload(BaseModel):
    operator: str = Field(min_length=1, description="发起转交的检修经办人")
    note: str | None = Field(default=None, description="转交备注")
    origin_segment: str | None = Field(
        default=None, description="旧页上该读数所属桥段；与重新定位结果不一致即视为改归"
    )


@router.get("/readings/{reading_id}/location")
def locate_reading(reading_id: int) -> dict[str, Any]:
    """按桥段历史与采集时刻重新定位读数，返回可退回经办人的定位依据。"""
    service: RawReadingService = service_for("raw_reading")
    located = service.locate(reading_id)
    if located is None:
        raise HTTPException(status_code=404, detail=f"采集读数 {reading_id} 不存在或已归档")
    return located


@router.post("/readings/{reading_id}/handoff", response_model=ActionResult)
def handoff_reading(reading_id: int, payload: HandoffPayload) -> ActionResult:
    """把一笔读数转交给质量标记办理；重复转交幂等，只生成一个质检待办。"""
    handoff_service = service_for("review_handoff")
    entry, message = handoff_service.handoff(
        reading_id, payload.operator, payload.note, payload.origin_segment
    )
    if entry is None:
        raise HTTPException(status_code=404, detail=message)
    return ActionResult(ok=True, message=message, entry=entry)
