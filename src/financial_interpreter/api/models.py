"""Request models for the financial HTTP API."""

from datetime import date

from pydantic import BaseModel


class CategoryUpdate(BaseModel):
    category: str | None = None


class JoinRequest(BaseModel):
    transaction_ids: list[str]
    description: str
    category: str | None = None
    reporting_amount: str | None = None
    reporting_currency: str | None = None


class SplitRequest(BaseModel):
    parts: list[dict[str, str | None]]


class TagsRequest(BaseModel):
    tags: list[str]


class ExportRequest(BaseModel):
    transaction_ids: list[str] = []


class HistoryImportRequest(BaseModel):
    worksheet: str | None = None
    year: int | None = None


class SettingsUpdate(BaseModel):
    values: dict[str, str | None] | None = None
    secrets: dict[str, str | None] | None = None


class ConnectionTestRequest(BaseModel):
    service: str = "all"


class AccountAliasRequest(BaseModel):
    alias: str | None = None


class ManualTransactionRequest(BaseModel):
    date: date
    description: str
    amount: str
    direction: str = "debit"
    account_id: str = "manual"
    category: str | None = None


class ManualTemplateRequest(BaseModel):
    name: str
    date: date
    description: str
    direction: str = "debit"
    account_id: str = "manual"
    category: str | None = None


class ClassificationRequest(BaseModel):
    expense_category: str
    transaction_category: str
    transaction_subcategory: str


class BatchClassificationRequest(ClassificationRequest):
    transaction_ids: list[str]


class ClassificationStageRequest(BaseModel):
    value: str


class ExclusionRuleRequest(BaseModel):
    name: str
    conditions: list[dict[str, str]] = []


class RuleConditionRequest(BaseModel):
    match_type: str
    pattern: str


class RuleRequest(BaseModel):
    name: str
    match_type: str | None = None
    pattern: str | None = None
    conditions: list[RuleConditionRequest] = []
    expense_category: str
    transaction_category: str
    transaction_subcategory: str
