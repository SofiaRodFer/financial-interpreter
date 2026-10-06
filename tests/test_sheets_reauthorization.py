import pytest

from financial_interpreter.modules.sheets_reauthorization import (
    GoogleSheetsNotConfigured,
    GoogleSheetsReauthorizationFailed,
    GoogleSheetsReauthorizationService,
)


class GoogleSheetsClientFake:
    def __init__(self, *, metadata=None, reauthorize_error=None, test_error=None):
        self.metadata = metadata or {"properties": {"title": "Planilha sintética"}}
        self.reauthorize_error = reauthorize_error
        self.test_error = test_error
        self.calls: list[str] = []

    def reauthorize(self):
        self.calls.append("reauthorize")
        if self.reauthorize_error:
            raise self.reauthorize_error

    def test_connection(self):
        self.calls.append("test_connection")
        if self.test_error:
            raise self.test_error
        return self.metadata


def test_reauthorization_reauthenticates_then_verifies_sheet_access():
    client = GoogleSheetsClientFake()

    result = GoogleSheetsReauthorizationService().reauthorize(client)

    assert client.calls == ["reauthorize", "test_connection"]
    assert result == {"status": "reauthorized", "spreadsheet": "Planilha sintética"}


def test_reauthorization_preserves_missing_sheet_title():
    result = GoogleSheetsReauthorizationService().reauthorize(
        GoogleSheetsClientFake(metadata={"properties": {}})
    )

    assert result == {"status": "reauthorized", "spreadsheet": None}


def test_reauthorization_requires_configured_client():
    with pytest.raises(GoogleSheetsNotConfigured, match="Google Sheets ainda não está configurado"):
        GoogleSheetsReauthorizationService().reauthorize(None)


@pytest.mark.parametrize("failure_step", ["reauthorize", "test_connection"])
def test_reauthorization_wraps_failures_from_both_steps(failure_step):
    error_attribute = {
        "reauthorize": "reauthorize_error",
        "test_connection": "test_error",
    }[failure_step]
    client = GoogleSheetsClientFake(
        **{error_attribute: RuntimeError(f"synthetic {failure_step} failure")}
    )

    with pytest.raises(
        GoogleSheetsReauthorizationFailed,
        match=f"synthetic {failure_step} failure",
    ):
        GoogleSheetsReauthorizationService().reauthorize(client)
