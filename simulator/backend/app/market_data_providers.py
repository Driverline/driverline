from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

PROVIDER_LICENSED_HISTORICAL = "licensed_historical"
PROVIDER_DERIV_API = "deriv_api"
PROVIDER_GENERATED_SCENARIO = "generated_scenario"
PROVIDER_SYNTHETIC_FIXTURE = "synthetic_fixture"

ALL_PROVIDER_CATEGORIES = frozenset(
    {
        PROVIDER_LICENSED_HISTORICAL,
        PROVIDER_DERIV_API,
        PROVIDER_GENERATED_SCENARIO,
        PROVIDER_SYNTHETIC_FIXTURE,
    }
)

RETENTION_PERMANENT_INTERNAL = "permanent_internal"
RETENTION_PERMANENT_LICENSED = "permanent_licensed"
RETENTION_EPHEMERAL_24H = "ephemeral_24h_cache"
RETENTION_RESTRICTED = "restricted_pending_permission"

ALL_RETENTION_CLASSES = frozenset(
    {
        RETENTION_PERMANENT_INTERNAL,
        RETENTION_PERMANENT_LICENSED,
        RETENTION_EPHEMERAL_24H,
        RETENTION_RESTRICTED,
    }
)

PERMITTED_USAGE_DEVELOPMENT = "development_testing"
PERMITTED_USAGE_REPLAY_EDUCATION = "replay_education"
PERMITTED_USAGE_PENDING_REVIEW = "pending_licence_review"


def source_type_to_provider_category(source_type: str) -> str:
    normalized = source_type.strip().lower()
    if normalized == "deriv_history":
        return PROVIDER_DERIV_API
    if normalized == "sample":
        return PROVIDER_SYNTHETIC_FIXTURE
    return PROVIDER_LICENSED_HISTORICAL


def default_retention_for_category(category: str) -> str:
    if category == PROVIDER_SYNTHETIC_FIXTURE:
        return RETENTION_PERMANENT_INTERNAL
    if category == PROVIDER_GENERATED_SCENARIO:
        return RETENTION_PERMANENT_INTERNAL
    if category == PROVIDER_DERIV_API:
        return RETENTION_RESTRICTED
    return RETENTION_PERMANENT_LICENSED


def default_permitted_usage_for_category(category: str) -> str:
    if category in {PROVIDER_SYNTHETIC_FIXTURE, PROVIDER_GENERATED_SCENARIO}:
        return PERMITTED_USAGE_DEVELOPMENT
    if category == PROVIDER_DERIV_API:
        return PERMITTED_USAGE_PENDING_REVIEW
    return PERMITTED_USAGE_REPLAY_EDUCATION


def default_licence_reference_for_category(category: str, source_type: str) -> str:
    if category == PROVIDER_SYNTHETIC_FIXTURE:
        return "internal-generated-sample"
    if category == PROVIDER_GENERATED_SCENARIO:
        return "internal-generated-scenario"
    if category == PROVIDER_DERIV_API:
        return "deriv-api-pending-written-permission"
    return f"operator-supplied-{source_type}"


def validate_dataset_licence_metadata(
    *,
    provider_category: str,
    source_type: str,
    licence_reference: str,
    permitted_usage: str,
    retention_classification: str,
) -> None:
    if provider_category not in ALL_PROVIDER_CATEGORIES:
        raise ValueError(f"Unsupported provider category: {provider_category}")
    if retention_classification not in ALL_RETENTION_CLASSES:
        raise ValueError(f"Unsupported retention classification: {retention_classification}")
    if not permitted_usage.strip():
        raise ValueError("Permitted usage is required.")
    if not licence_reference.strip():
        raise ValueError("Licence reference is required.")
    if provider_category == PROVIDER_DERIV_API:
        if licence_reference.strip() == "deriv-api-pending-written-permission":
            raise ValueError(
                "Deriv API data cannot be imported without an approved licence reference."
            )
        if retention_classification != RETENTION_PERMANENT_LICENSED:
            raise ValueError(
                "Deriv API data requires an approved permanent licensed retention classification."
            )
    if provider_category == PROVIDER_DERIV_API and retention_classification == RETENTION_EPHEMERAL_24H:
        if not licence_reference.strip():
            raise ValueError("Deriv API cache data requires a licence reference.")


class DataProvider(Protocol):
    category: str
    name: str

    def describe(self) -> dict[str, Any]:
        ...


@dataclass
class SyntheticFixtureProvider:
    category: str = PROVIDER_SYNTHETIC_FIXTURE
    name: str = "synthetic_fixture"

    def describe(self) -> dict[str, Any]:
        return {
            "category": self.category,
            "name": self.name,
            "description": "Internally generated sample data for development and testing.",
            "retention": RETENTION_PERMANENT_INTERNAL,
        }


@dataclass
class GeneratedScenarioProvider:
    category: str = PROVIDER_GENERATED_SCENARIO
    name: str = "generated_scenario"

    def describe(self) -> dict[str, Any]:
        return {
            "category": self.category,
            "name": self.name,
            "description": "Independently generated market scenarios for classroom use.",
            "retention": RETENTION_PERMANENT_INTERNAL,
        }


@dataclass
class DerivApiProvider:
    category: str = PROVIDER_DERIV_API
    name: str = "deriv_api"

    def describe(self) -> dict[str, Any]:
        return {
            "category": self.category,
            "name": self.name,
            "description": "Deriv API data. Permanent storage requires written permission.",
            "retention": RETENTION_RESTRICTED,
        }


@dataclass
class LicensedHistoricalProvider:
    category: str = PROVIDER_LICENSED_HISTORICAL
    name: str = "licensed_historical"

    def describe(self) -> dict[str, Any]:
        return {
            "category": self.category,
            "name": self.name,
            "description": "Licensed historical market data with an approved licence reference.",
            "retention": RETENTION_PERMANENT_LICENSED,
        }


def provider_for_category(category: str) -> DataProvider:
    if category == PROVIDER_SYNTHETIC_FIXTURE:
        return SyntheticFixtureProvider()
    if category == PROVIDER_GENERATED_SCENARIO:
        return GeneratedScenarioProvider()
    if category == PROVIDER_DERIV_API:
        return DerivApiProvider()
    if category == PROVIDER_LICENSED_HISTORICAL:
        return LicensedHistoricalProvider()
    raise ValueError(f"Unknown provider category: {category}")