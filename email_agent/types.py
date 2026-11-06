from __future__ import annotations

from dataclasses import dataclass
import math
from decimal import Decimal, InvalidOperation
from typing import Any, Optional, Protocol


@dataclass(frozen=True)
class InboundEmail:
    sender: str
    subject: str
    body: str


@dataclass(frozen=True)
class Settings:
    fast_model: str
    frontier_model: str
    verify_model: str
    extraction_threshold: float = 0.9
    verification_threshold: float = 0.95
    refund_handoff_above_usd: str = "20.00"

    def __post_init__(self):
        if any(not isinstance(m, str) or not m.strip() for m in (self.fast_model, self.frontier_model, self.verify_model)):
            raise ValueError("All three model roles must be configured")
        if self.fast_model == self.frontier_model:
            raise ValueError("Use a distinct, more capable frontier model for low-confidence extraction")
        for threshold in (self.extraction_threshold, self.verification_threshold):
            if type(threshold) not in (int, float) or not math.isfinite(threshold) or not 0 < threshold <= 1:
                raise ValueError("Confidence thresholds must be between zero (exclusive) and one")
        try:
            limit = Decimal(self.refund_handoff_above_usd)
            if not limit.is_finite() or limit < 0:
                raise ValueError("Refund limit must be a finite non-negative USD amount")
        except (InvalidOperation, TypeError):
            raise ValueError("Invalid refund limit") from None


@dataclass(frozen=True)
class ModelRequest:
    stage: str
    model: str
    system: str
    payload: dict
    schema: dict


@dataclass(frozen=True)
class ModelResult:
    data: Any
    model: str
    input_tokens: Optional[int] = None
    output_tokens: Optional[int] = None
    cost_usd: Optional[float] = None
    request_id: Optional[str] = None


class Model(Protocol):
    def generate(self, request: ModelRequest) -> ModelResult: ...


class ModelError(Exception):
    """A safe error code with optional usage for an unsuccessful model call."""
    def __init__(self, code: str, usage: Optional[ModelResult] = None):
        super().__init__(code)
        self.code = code
        self.usage = usage


class InvalidData(ValueError):
    pass
