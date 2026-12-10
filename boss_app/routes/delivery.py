"""桌面端按简历投递的任务接口。"""

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, field_validator
from typing import Literal

from ..config import CITY_MAP
from ..services.delivery import resume_delivery

router = APIRouter(prefix="/api/delivery", tags=["简历投递"])


class DeliveryRequest(BaseModel):
    city: str = "全国"
    source: Literal["direction", "boss_recommend"] = "direction"

    @field_validator("city")
    @classmethod
    def valid_city(cls, value):
        value = value.strip() or "全国"
        if value != "全国" and value not in CITY_MAP:
            raise ValueError("请选择支持的地区")
        return value


@router.post("/start")
async def start_delivery(req: DeliveryRequest):
    try:
        return await resume_delivery.start(req.city, source=req.source)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("/status")
async def delivery_status():
    return resume_delivery.status()


@router.post("/stop")
async def stop_delivery():
    return resume_delivery.stop()
