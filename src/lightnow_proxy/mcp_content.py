"""MCP tool normalization over the shared local content inspector.

Registry owns the effective rules and tool grants. This module neither resolves
resources nor sends content to Registry or a classification provider.
"""

import time
from functools import cache
from typing import Literal

from mcp.types import CallToolResult
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, ValidationError, field_validator, model_validator

from lightnow_gateway.inspection_contract import (
    CONTENT_CLASSES, COVERAGE_PROFILE, CREDENTIAL_DETECTOR_CAPABILITY, ENGINE_VERSION,
    INSPECTION_CAPABILITY, MAX_SCAN_SECONDS, MAX_SCAN_STRINGS, MCP_CONTENT_CAPABILITY,
    PERSONAL_RECORD_CAPABILITY, active_inspection_rules, valid_classes, valid_term,
)

_FINDING_RULE = {
    "pem_private_key": "pem_private_keys",
    "api_credential": "api_credentials",
    "confidential_term": "confidential_terms",
    **{name: name for name in CONTENT_CLASSES},
}
_RULE_IDS = frozenset(_FINDING_RULE.values())
_GAPS = frozenset({"unsupported_structure", "unsupported_inline_part", "inspection_limit"})


class McpInspectionUnavailable(ValueError):
    def __init__(self):
        super().__init__("MCP_INSPECTION_UNAVAILABLE")


class McpContentRules(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, hide_input_in_errors=True)

    block_pem_private_keys: StrictBool
    block_api_credentials: StrictBool
    blocked_terms: list[str | dict[str, str]] = Field(max_length=64, repr=False)
    blocked_data_classes: list[str] = Field(max_length=len(CONTENT_CLASSES))

    @field_validator("blocked_terms")
    @classmethod
    def terms_are_supported(cls, terms):
        if not all(map(valid_term, terms)):
            raise ValueError("Invalid confidential terms")
        return terms

    @field_validator("blocked_data_classes")
    @classmethod
    def classes_are_supported(cls, classes):
        if not valid_classes(classes, available=CONTENT_CLASSES):
            raise ValueError("Invalid data classes")
        return classes


class McpContentContext(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, hide_input_in_errors=True)

    schema_version: Literal[1]
    capability: Literal[MCP_CONTENT_CAPABILITY]
    required: StrictBool
    rules: McpContentRules = Field(repr=False)

    @field_validator("schema_version", mode="before")
    @classmethod
    def exact_version(cls, version):
        if type(version) is not int or version != 1:
            raise ValueError("Unsupported inspection context")
        return version

    @property
    def active_rules(self):
        return active_inspection_rules(**self.rules.model_dump())

    @model_validator(mode="after")
    def requirement_matches_detector_conditions(self):
        if self.required is not bool(self.active_rules):
            raise ValueError("Inconsistent inspection context")
        return self


class McpStageEvidence(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)

    decision: Literal["allow", "block", "uninspectable", "error"]
    coverage: Literal["complete", "incomplete", "failed"]
    applied_rules: list[str] = Field(max_length=len(_RULE_IDS))
    findings: list[str] = Field(max_length=1)
    text_values_scanned: StrictInt | None = Field(default=None, ge=0, le=MAX_SCAN_STRINGS)
    coverage_gap: str | None = None

    @model_validator(mode="after")
    def fixed_facts_only(self):
        if len(set(self.applied_rules)) != len(self.applied_rules) or not set(self.applied_rules) <= _RULE_IDS:
            raise ValueError("Invalid inspection rules")
        expected = {"allow": "complete", "block": "complete", "uninspectable": "incomplete", "error": "failed"}
        if self.coverage != expected[self.decision]:
            raise ValueError("Invalid coverage")
        if self.decision == "block":
            if len(self.findings) != 1 or _FINDING_RULE.get(self.findings[0]) not in self.applied_rules:
                raise ValueError("Invalid finding")
        elif self.findings:
            raise ValueError("Unexpected finding")
        if self.decision == "uninspectable":
            if self.coverage_gap not in _GAPS:
                raise ValueError("Invalid coverage gap")
        elif self.coverage_gap is not None:
            raise ValueError("Unexpected coverage gap")
        if self.decision == "error" and self.text_values_scanned is not None:
            raise ValueError("Unknown scan count")
        if self.decision != "error" and "text_values_scanned" in self.model_fields_set and self.text_values_scanned is None:
            raise ValueError("Invalid scan count")
        return self


class McpCallEvidence(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)

    schema_version: Literal[1]
    coverage_profile: Literal[COVERAGE_PROFILE]
    arguments: McpStageEvidence
    result: McpStageEvidence | None = None
    result_delivery: Literal["released", "withheld", "not_produced", "unknown"]

    @field_validator("schema_version", mode="before")
    @classmethod
    def exact_version(cls, version):
        return McpContentContext.exact_version(version)

    @model_validator(mode="after")
    def truthful_delivery(self):
        if "result" in self.model_fields_set and self.result is None:
            raise ValueError("An absent result is omitted")
        if self.result_delivery in {"released", "withheld"}:
            if self.arguments.decision != "allow" or self.result is None:
                raise ValueError("Missing inspected result")
            if (self.result.decision == "allow") != (self.result_delivery == "released"):
                raise ValueError("Invalid result release")
        elif self.result is not None or (self.result_delivery == "unknown" and self.arguments.decision != "allow"):
            raise ValueError("Unexpected result")
        return self


def call_evidence(arguments: dict, result: dict | None, delivery: str) -> dict:
    value = {"schema_version": 1, "coverage_profile": COVERAGE_PROFILE,
             "arguments": arguments, "result_delivery": delivery}
    if result is not None:
        value["result"] = result
    return validate_call_evidence(value)


def validate_call_evidence(value: dict) -> dict:
    try:
        return McpCallEvidence.model_validate(value).model_dump(exclude_unset=True)
    except (ValidationError, TypeError, ValueError):
        raise McpInspectionUnavailable() from None


def parse_content_inspection(value) -> McpContentContext:
    try:
        context = McpContentContext.model_validate(value)
        if context.required:
            initialize_inspection()
        return context
    except (ValidationError, TypeError, ValueError):
        # Validation errors can retain confidential rule parameters. Only the
        # fixed configuration code belongs in downstream errors or logs.
        raise McpInspectionUnavailable() from None


@cache
def initialize_inspection():
    """Load only for managed inspection. A failed self-test must never be cached."""
    try:
        from lightnow_gateway import inspection_engine

        info = inspection_engine.self_test()
        expected = (INSPECTION_CAPABILITY, CREDENTIAL_DETECTOR_CAPABILITY, PERSONAL_RECORD_CAPABILITY)
        if (type(info["version"]) is not int or info["version"] != ENGINE_VERSION
                or info["profile"] != COVERAGE_PROFILE or info["capabilities"] != expected
                or not callable(inspection_engine.inspect)):
            raise McpInspectionUnavailable()
        return inspection_engine, expected
    except Exception:
        raise McpInspectionUnavailable() from None


def failure_evidence(context):
    return {"decision": "error", "coverage": "failed", "applied_rules": context.active_rules,
            "findings": [], "text_values_scanned": None, "coverage_gap": None}


def _unsupported(context):
    return {"decision": "uninspectable", "coverage": "incomplete", "applied_rules": context.active_rules,
            "findings": [], "text_values_scanned": 0, "coverage_gap": "unsupported_inline_part"}


def _inspect(value, context, *, stage, is_active=None):
    try:
        engine, _ = initialize_inspection()
        deadline = time.monotonic() + MAX_SCAN_SECONDS
        result = engine.inspect(
            value, version=ENGINE_VERSION, profile=COVERAGE_PROFILE, stage=stage,
            rules=context.rules.model_dump(), deadline=deadline, is_active=is_active,
        )
        if time.monotonic() >= deadline or (is_active is not None and not is_active()):
            return failure_evidence(context)
        evidence = McpStageEvidence.model_validate(result)
        if evidence.applied_rules != context.active_rules or evidence.model_fields_set != set(McpStageEvidence.model_fields):
            return failure_evidence(context)
        return evidence.model_dump()
    except Exception:
        return failure_evidence(context)


def inspect_arguments(arguments: dict, context: McpContentContext, *, is_active=None) -> dict:
    return _inspect(arguments, context, stage="arguments", is_active=is_active)


def inspect_result(result: CallToolResult, context: McpContentContext, *, is_active=None) -> dict:
    if any(part.type != "text" for part in result.content):
        return _unsupported(context)
    try:
        # Include error text, structuredContent, annotations and JSON metadata.
        # The complete SDK result is inspected, never rewritten or partially
        # released. Other MCP content types need separate qualification.
        value = result.model_dump(by_alias=True, mode="json", exclude_none=True)
    except Exception:
        return failure_evidence(context)
    return _inspect(value, context, stage="result", is_active=is_active)
