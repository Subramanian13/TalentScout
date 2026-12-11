"""ASGI entry point: ``uvicorn talentscout.api.main:app_factory --factory``."""
from talentscout.api.app import create_app


def app_factory():
    return create_app()
