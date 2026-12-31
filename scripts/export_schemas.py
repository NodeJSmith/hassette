#!/usr/bin/env python3
"""Export JSON Schemas for frontend type generation and config validation.

Creates a minimal Hassette stub (no Home Assistant connection required) to
extract the FastAPI OpenAPI schema and the WsServerMessage Pydantic JSON
Schema.  Also exports the HassetteConfig JSON Schema for IDE autocompletion
(SchemaStore publication is a separate follow-up step).

Outputs:

- ``frontend/openapi.json``  — for ``openapi-typescript``
- ``frontend/ws-schema.json`` — for ``generate-ws-types.cjs`` and ``compile-validators.cjs``
- ``hassette.schema.json``   — for IDE/SchemaStore TOML validation
- ``frontend/src/utils/hassette-parts.generated.ts`` — the web UI's words for Hassette's parts and freezes

Usage::

    python scripts/export_schemas.py
    python scripts/export_schemas.py --types  # also generates TypeScript types
"""

import argparse
import json
import subprocess
from pathlib import Path

from schema_helpers import (
    build_config_schema,
    build_openapi_schema,
    build_parts_module,
    build_ws_schema,
    create_stub_hassette,
)


def main() -> None:
    parser = argparse.ArgumentParser(description="Export OpenAPI, WebSocket, and config JSON Schemas.")
    parser.add_argument(
        "--types",
        action="store_true",
        help="Also run openapi-typescript to generate frontend/src/api/generated-types.ts",
    )
    args = parser.parse_args()

    repo_root = Path(__file__).resolve().parent.parent
    frontend_dir = repo_root / "frontend"
    frontend_dir.mkdir(exist_ok=True)

    # Config schema (hassette.toml)
    config_schema = build_config_schema()
    config_schema_path = repo_root / "hassette.schema.json"
    config_schema_path.write_text(json.dumps(config_schema, indent=2) + "\n")
    print(f"Wrote {config_schema_path}")

    # OpenAPI schema
    stub = create_stub_hassette()
    openapi = build_openapi_schema(stub)
    openapi_path = frontend_dir / "openapi.json"
    openapi_path.write_text(json.dumps(openapi, indent=2) + "\n")
    print(f"Wrote {openapi_path}")

    # WebSocket message schema
    ws_schema = build_ws_schema()
    ws_schema_path = frontend_dir / "ws-schema.json"
    ws_schema_path.write_text(json.dumps(ws_schema, indent=2) + "\n")
    print(f"Wrote {ws_schema_path}")

    # Hassette's parts, as the web UI lists them
    parts_path = frontend_dir / "src" / "utils" / "hassette-parts.generated.ts"
    parts_path.write_text(build_parts_module())
    print(f"Wrote {parts_path}")

    # TypeScript types (optional)
    if args.types:
        scripts_dir = repo_root / "scripts"

        print("Running openapi-typescript...")
        try:
            subprocess.run(
                ["npx", "openapi-typescript", "openapi.json", "-o", "src/api/generated-types.ts"],
                cwd=frontend_dir,
                check=True,
            )
        except FileNotFoundError as exc:
            raise SystemExit("openapi-typescript not found — run `npm ci` in the frontend directory first") from exc
        except subprocess.CalledProcessError as exc:
            raise SystemExit(
                f"openapi-typescript failed (exit {exc.returncode})"
                " — run `npm ci` in the frontend directory if dependencies are missing"
            ) from exc
        generated_path = frontend_dir / "src" / "api" / "generated-types.ts"
        print(f"Wrote {generated_path}")

        print("Running generate-ws-types...")
        try:
            subprocess.run(
                ["node", str(scripts_dir / "generate-ws-types.cjs")],
                cwd=frontend_dir,
                check=True,
            )
        except FileNotFoundError as exc:
            raise SystemExit("node not found — Node.js is required for WS type generation") from exc
        except subprocess.CalledProcessError as exc:
            raise SystemExit(
                f"generate-ws-types.cjs failed (exit {exc.returncode})"
                " — run `npm ci` in the frontend directory if dependencies are missing"
            ) from exc

        print("Running compile-validators...")
        try:
            subprocess.run(
                ["node", str(scripts_dir / "compile-validators.cjs")],
                cwd=frontend_dir,
                check=True,
            )
        except FileNotFoundError as exc:
            raise SystemExit("node not found — Node.js is required for validator compilation") from exc
        except subprocess.CalledProcessError as exc:
            raise SystemExit(
                f"compile-validators.cjs failed (exit {exc.returncode})"
                " — run `npm ci` in the frontend directory if dependencies are missing"
            ) from exc


if __name__ == "__main__":
    main()
