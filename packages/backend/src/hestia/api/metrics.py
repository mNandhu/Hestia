"""Process metrics for the management listener."""

from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from hestia.services.history import OperationTrigger
from hestia.services.runtime import Runtime, get_runtime

router = APIRouter(tags=["metrics"])


class WakeMetricsView(BaseModel):
    count: int
    ok: int
    failed: int
    total_duration_s: float
    last_duration_s: float
    max_duration_s: float


class ServiceMetricsView(BaseModel):
    requests_total: int
    status_classes: dict[Literal["2xx", "3xx", "4xx", "5xx"], int]
    errors: dict[str, int]
    wakes: WakeMetricsView
    stops: dict[OperationTrigger, int]


class MetricsView(BaseModel):
    uptime_s: float
    services: dict[str, ServiceMetricsView]


@router.get("/metrics", summary="Read gateway metrics")
async def get_metrics(rt: Runtime = Depends(get_runtime)) -> MetricsView:
    """Counters reset when Hestia restarts. A service appears after its first recorded
    request or lifecycle operation."""
    return MetricsView.model_validate(rt.metrics.snapshot())
