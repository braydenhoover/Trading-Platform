"""SECURITY, Operator controls (D-048): the unauthenticated API exposes only health checks.

Adding a route fails this test on purpose: any operator or trading endpoint
needs authentication and the owner's approval first.
"""

from __future__ import annotations

from pathlib import Path

from fastapi.routing import APIRoute

from tradeplat.api.main import create_app


def test_api_exposes_only_health_endpoints() -> None:
    app = create_app(lambda: None)  # type: ignore[arg-type,return-value]
    routes = {
        (r.path, method)
        for r in app.routes
        if isinstance(r, APIRoute)
        for method in (r.methods or set())
    }
    assert routes == {("/healthz", "GET"), ("/readyz", "GET")}
    assert app.docs_url is None
    assert app.redoc_url is None


def test_api_does_not_import_operator_controls() -> None:
    import tradeplat.api.main as api

    source = Path(api.__file__).read_text(encoding="utf-8")
    for name in ("tradeplat.ops", "kill_switch", "reconcile", "pipeline"):
        assert name not in source
