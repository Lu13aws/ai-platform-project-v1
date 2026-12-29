"""Direct-invoke smoke test shared by every Lambda handler.

{"action": "smoke_test"} proves a healthy cold start without running a pipeline: the handler module
imported, secrets were loaded, settings validated and the database answers SELECT 1. API Gateway and
EventBridge events carry no top-level "action" key, so this is reachable only with
lambda:InvokeFunction. It never reads or writes application data.
"""

import urllib.error
import urllib.request
from collections.abc import Callable

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from aiplatform.loop import run_preserving_loop


def _public_engine() -> AsyncEngine:
    from aiplatform.storage.database import create_oneshot_engine

    return create_oneshot_engine()


async def _ping(engine: AsyncEngine) -> None:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    finally:
        await engine.dispose()  # asyncio.run() gives every call its own event loop


def outbound_check() -> dict:
    """Raise if the function has no internet, i.e. the NAT instance forwards nothing.

    Raising is the point: Lambda counts it as an error, and the alarm on that metric sends the mail.
    Any HTTP answer proves the way out, also a 401. Two hosts, so an outage of one is no false alarm.
    """
    errors = []
    for url in ("https://api.openai.com/v1/models", "https://api.anthropic.com/v1/models"):
        try:
            urllib.request.urlopen(url, timeout=10).close()  # noqa: S310 - fixed https URLs
            return {"outbound": "ok"}
        except urllib.error.HTTPError:
            return {"outbound": "ok"}
        except OSError as exc:
            errors.append(f"{type(exc).__name__}: {exc}")
    raise RuntimeError("no outbound internet access: " + "; ".join(errors))


def handle_smoke_test(
    event, function_name: str, get_engine: Callable[[], AsyncEngine] = _public_engine
) -> dict | None:
    """Result for {"action": "smoke_test"}; None for every other event so the handler carries on."""
    if not isinstance(event, dict) or event.get("action") != "smoke_test":
        return None

    from aiplatform.settings import settings

    result = {"function": function_name, "app_env": settings.app_env}
    try:
        run_preserving_loop(_ping(get_engine()))
        outcome = {"status": "ok", **result, "database": "ok"}
    except Exception as exc:
        outcome = {"status": "error", **result, "database": f"{type(exc).__name__}: {str(exc)[:200]}"}
    return outcome
