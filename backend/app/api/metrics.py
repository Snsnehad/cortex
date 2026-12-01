"""GET /metrics: Prometheus exposition (TASK-09.04).

Outside /api/v1 (scrapers expect /metrics); in the OpenAPI schema like every route (the
tenant-isolation registry finds routes there; nothing may hide from it). With
``metrics.token`` set, a scraper must send ``Authorization: Bearer <token>`` (compared in
constant time); staging and production refuse to start without one (settings). Without a
token (local development) anyone who reaches the port can read it, so it must stay off
public routes either way (API_SPECIFICATION: Operational).
"""

import hmac

from fastapi import APIRouter, Request, Response

from app.core.errors import AuthenticationError
from app.core.metrics import exposition
from app.dependencies.settings import SettingsDep

METRICS_PATH = "/metrics"

router = APIRouter()


@router.get(METRICS_PATH, tags=["operations"])
async def metrics(request: Request, settings: SettingsDep) -> Response:
    token = settings.metrics.token
    if token is not None:
        sent = request.headers.get("authorization", "")
        expected = f"Bearer {token.get_secret_value()}"
        if not hmac.compare_digest(sent.encode(), expected.encode()):
            raise AuthenticationError("A valid metrics token is required.")
    body, content_type = exposition()
    return Response(content=body, media_type=content_type)
