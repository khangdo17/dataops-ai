"""Print the OpenAPI document to stdout: ``python -m dataops_ai.openapi_export``.

Builds the app with fixed dev settings so it needs no environment and never connects to a DB.
"""

from __future__ import annotations

import json

from dataops_ai.api.app import create_app
from dataops_ai.api.config import Settings


def main() -> None:
    settings = Settings(app_env="dev", database_url="postgresql+psycopg://x:x@localhost/x")
    print(json.dumps(create_app(settings).openapi(), indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
