"""Run one hosted process with explicit configuration and sanitized failures."""

from __future__ import annotations

import argparse
import os
import platform


def main() -> None:
    parser = argparse.ArgumentParser(description="Runtime Linux OCI")
    parser.add_argument("process", choices=("api", "intake", "drive"))
    args = parser.parse_args()
    if platform.system() != "Linux":
        parser.error("O runtime hospedado exige Linux")
    if os.getenv("APP_RUNTIME_MODE") != "hosted":
        parser.error("Configure APP_RUNTIME_MODE=hosted explicitamente")
    if os.getenv("OCI_AUTH_MODE", "instance_principal") != "instance_principal":
        parser.error("O runtime hospedado exige OCI instance_principal")
    os.environ["PYTHON_DOTENV_DISABLED"] = "1"
    try:
        if args.process == "api":
            import uvicorn

            from financial_interpreter.api.app import create_app

            # Build before binding the port: missing credentials must fail startup.
            app = create_app()
            uvicorn.run(
                app,
                host="127.0.0.1",
                port=8080,
                access_log=False,
                proxy_headers=False,
                server_header=False,
            )
        else:
            from financial_interpreter.entrypoints.cli import (
                _run_document_intake_worker,
                _run_drive_move_worker,
            )

            runner = (
                _run_document_intake_worker
                if args.process == "intake"
                else _run_drive_move_worker
            )
            runner(parser)
    except Exception:  # noqa: BLE001 - provider/DSN errors must not reach journald.
        parser.exit(
            1,
            "Falha no runtime hospedado; confira configuração, IAM e serviços externos.\n",
        )


if __name__ == "__main__":
    main()
