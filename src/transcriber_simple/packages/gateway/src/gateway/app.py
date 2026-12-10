"""Application entry point."""

import uvicorn

from common.logging_config import configure_logging
from gateway.api import APIServer
from gateway.config import Settings

settings = Settings()
configure_logging(settings.server.log_level)

api_server = APIServer(settings=settings)
app = api_server.get_app()


def main() -> None:
    """Main entry point for API server."""
    # When running with reload or multiple workers, use import string
    # This is required by uvicorn for subprocess spawning
    app_import = "gateway.app:app"

    uvicorn.run(
        app_import,
        host=settings.server.host,
        port=settings.server.port,
        reload=settings.server.reload,
        log_config=None,
    )


if __name__ == "__main__":
    main()
