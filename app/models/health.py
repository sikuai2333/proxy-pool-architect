from typing import Literal

from pydantic import BaseModel


class HealthResponse(BaseModel):
    """Minimal public liveness payload; intentionally reveals nothing else."""

    status: Literal["ok", "error"]
