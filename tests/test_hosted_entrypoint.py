import sys

import pytest

from financial_interpreter.entrypoints import hosted


@pytest.fixture
def runtime(monkeypatch):
    monkeypatch.setattr(hosted.platform, "system", lambda: "Linux")
    monkeypatch.setenv("APP_RUNTIME_MODE", "hosted")
    monkeypatch.setenv("OCI_AUTH_MODE", "instance_principal")
    monkeypatch.setattr(sys, "argv", ["hosted", "api"])


@pytest.mark.parametrize(
    "key,value", [("APP_RUNTIME_MODE", "local"), ("OCI_AUTH_MODE", "api_key")]
)
def test_rejects_local_runtime_before_loading_app(runtime, monkeypatch, key, value):
    monkeypatch.setenv(key, value)
    with pytest.raises(SystemExit) as exc:
        hosted.main()
    assert exc.value.code == 2


def test_binds_only_loopback_after_composing_and_disables_access_logs(
    runtime, monkeypatch
):
    import uvicorn

    from financial_interpreter.api import app

    application = object()
    calls = []
    monkeypatch.setattr(app, "create_app", lambda: application)
    monkeypatch.setattr(
        uvicorn, "run", lambda *args, **kwargs: calls.append((args, kwargs))
    )
    hosted.main()
    assert calls == [
        (
            (application,),
            {
                "host": "127.0.0.1",
                "port": 8080,
                "access_log": False,
                "proxy_headers": False,
                "server_header": False,
            },
        )
    ]
    assert hosted.os.environ["PYTHON_DOTENV_DISABLED"] == "1"


def test_provider_failure_does_not_bind_port_or_expose_details(
    runtime, monkeypatch, capsys
):
    import uvicorn

    from financial_interpreter.api import app

    def failed():
        raise RuntimeError("postgresql://do-not-log-password")

    monkeypatch.setattr(app, "create_app", failed)
    monkeypatch.setattr(
        uvicorn, "run", lambda *a, **kw: pytest.fail("port bound after failure")
    )
    with pytest.raises(SystemExit) as exc:
        hosted.main()
    assert exc.value.code == 1
    assert "do-not-log-password" not in capsys.readouterr().err


@pytest.mark.parametrize(
    "process,attribute",
    [("intake", "_run_document_intake_worker"), ("drive", "_run_drive_move_worker")],
)
def test_routes_workers_to_existing_signal_aware_runners(
    runtime, monkeypatch, process, attribute
):
    from financial_interpreter.entrypoints import cli

    calls = []
    monkeypatch.setattr(sys, "argv", ["hosted", process])
    monkeypatch.setattr(cli, attribute, lambda parser: calls.append(parser.prog))
    hosted.main()
    assert calls == ["hosted"]
