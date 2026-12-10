"""M1 model gateway.

Business code never talks to a model SDK directly: it asks this package for a
*model alias*, and the gateway resolves the alias to a concrete provider/model,
enforces quota, caches, meters and falls back. See ``service.ModelGateway``.
"""

from __future__ import annotations

from app.gateway.service import ChatOutcome, ModelGateway

__all__ = ["ChatOutcome", "ModelGateway"]
