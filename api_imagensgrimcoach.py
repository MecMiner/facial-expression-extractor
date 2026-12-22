"""Ponto de entrada compatível para execução direta (`python api_imagensgrimcoach.py` ou Uvicorn)."""

from app.core.config import get_settings
from app.main import app

__all__ = ["app"]


if __name__ == "__main__":
    import uvicorn

    settings = get_settings()
    uvicorn.run(
        "app.main:app",
        host=settings.app_host,
        port=settings.app_port,
        reload=settings.app_env == "development",
        server_header=False,
    )
