"""Error codes used by the simulation and how each one is classified.

ERROR_REGISTRY maps an error code to (category, class). The category (TRANSIENT, PERMANENT,
DATA_QUALITY, SYSTEM) tells the services whether to retry, park or quarantine a record, and the
class is written to logs and metrics. This is a subset of the registry in
docs/D4_Error_Handling_Retry_Framework_v1.md.
"""
from __future__ import annotations

ERROR_REGISTRY: dict[str, tuple[str, str]] = {
    # Extraction (SAP)
    "ERR-EXT-005": ("TRANSIENT", "CLS-TRN-01"),  # OData package read timeout / TCP reset
    "ERR-EXT-006": ("TRANSIENT", "CLS-TRN-03"),  # 503/504 from Web Dispatcher / Gateway
    "ERR-EXT-007": ("PERMANENT", "CLS-PRM-01"),  # 401/403 technical user
    "ERR-EXT-010": ("TRANSIENT", "CLS-TRN-01"),  # package integrity ($inlinecount mismatch)
    "ERR-EXT-011": ("PERMANENT", "CLS-PRM-03"),  # delta token unknown / expired in ODQ
    # Transformation
    "ERR-MAP-001": ("DATA_QUALITY", "CLS-DQ-01"),
    "ERR-MAP-002": ("DATA_QUALITY", "CLS-DQ-01"),
    "ERR-MAP-003": ("DATA_QUALITY", "CLS-DQ-02"),
    "ERR-MAP-004": ("DATA_QUALITY", "CLS-DQ-01"),
    "ERR-MAP-006": ("PERMANENT", "CLS-PRM-02"),
    "ERR-MAP-008": ("PERMANENT", "CLS-PRM-03"),
    "ERR-MAP-009": ("DATA_QUALITY", "CLS-DQ-02"),
    "ERR-MAP-010": ("DATA_QUALITY", "CLS-DQ-01"),
    "ERR-MAP-011": ("DATA_QUALITY", "CLS-DQ-01"),
    "ERR-MAP-012": ("DATA_QUALITY", "CLS-DQ-01"),
    "ERR-MAP-013": ("DATA_QUALITY", "CLS-DQ-02"),
    "ERR-MAP-014": ("PERMANENT", "CLS-PRM-02"),
    "ERR-MAP-015": ("DATA_QUALITY", "CLS-DQ-01"),
    "ERR-MAP-018": ("DATA_QUALITY", "CLS-DQ-01"),
    "ERR-MAP-019": ("DATA_QUALITY", "CLS-DQ-02"),
    "ERR-MAP-020": ("DATA_QUALITY", "CLS-DQ-01"),
    "ERR-MAP-023": ("DATA_QUALITY", "CLS-DQ-01"),
    # Load (FinSight)
    "ERR-LOAD-001": ("TRANSIENT", "CLS-TRN-02"),
    "ERR-LOAD-002": ("TRANSIENT", "CLS-TRN-03"),
    "ERR-LOAD-003": ("PERMANENT", "CLS-DQ-01"),
    "ERR-LOAD-004": ("PERMANENT", "CLS-DQ-02"),
    "ERR-LOAD-005": ("PERMANENT", "CLS-PRM-01"),
    "ERR-LOAD-006": ("PERMANENT", "CLS-PRM-01"),
    "ERR-LOAD-007": ("PERMANENT", "CLS-PRM-01"),
    "ERR-LOAD-008": ("PERMANENT", "CLS-PRM-03"),
    "ERR-LOAD-009": ("PERMANENT", "CLS-PRM-02"),
    "ERR-LOAD-010": ("DATA_QUALITY", "CLS-DQ-01"),
    "ERR-LOAD-011": ("DATA_QUALITY", "CLS-DQ-01"),
    "ERR-LOAD-012": ("DATA_QUALITY", "CLS-DQ-02"),
    "ERR-LOAD-013": ("TRANSIENT", "CLS-TRN-04"),
    "ERR-LOAD-014": ("DATA_QUALITY", "CLS-DQ-02"),
    "ERR-LOAD-015": ("SYSTEM", "CLS-SYS-01"),
    "ERR-LOAD-016": ("TRANSIENT", "CLS-TRN-03"),
    "ERR-LOAD-017": ("TRANSIENT", "CLS-TRN-01"),
    "ERR-LOAD-020": ("TRANSIENT", "CLS-TRN-03"),
    "ERR-LOAD-021": ("PERMANENT", "CLS-PRM-01"),
    "ERR-LOAD-022": ("TRANSIENT", "CLS-TRN-01"),
    # Reconciliation
    "ERR-RECON-001": ("DATA_QUALITY", "CLS-DQ-01"),
    "ERR-RECON-002": ("DATA_QUALITY", "CLS-DQ-01"),
    "ERR-RECON-005": ("DATA_QUALITY", "CLS-DQ-02"),
    # System
    "ERR-SYS-003": ("SYSTEM", "CLS-SYS-01"),
}

# Error code returned in a FinSight error response -> our loader error code
FINSIGHT_CODE_TO_ERR: dict[str, str] = {
    "RATE_LIMITED": "ERR-LOAD-001",
    "SERVICE_UNAVAILABLE": "ERR-LOAD-002",
    "BUSINESS_RULE_VIOLATION": "ERR-LOAD-003",
    "DUPLICATE_ENTRY": "ERR-LOAD-004",
    "TOKEN_EXPIRED": "ERR-LOAD-005",
    "INVALID_TOKEN": "ERR-LOAD-006",
    "INSUFFICIENT_SCOPE": "ERR-LOAD-007",
    "TENANT_LOCKED": "ERR-LOAD-008",
    "INVALID_REQUEST": "ERR-LOAD-009",
    "INVALID_DATE_FORMAT": "ERR-LOAD-010",
    "INVALID_CURRENCY_CODE": "ERR-LOAD-011",
    "RESOURCE_NOT_FOUND": "ERR-LOAD-012",
    "CONCURRENT_MODIFICATION": "ERR-LOAD-013",
    "REFERENTIAL_INTEGRITY": "ERR-LOAD-014",
    "INTERNAL_ERROR": "ERR-LOAD-015",
    "GATEWAY_TIMEOUT": "ERR-LOAD-016",
}


def error_class(code: str) -> str:
    """Return the error class of `code`, or CLS-SYS-01 for unknown codes."""
    return ERROR_REGISTRY.get(code, ("SYSTEM", "CLS-SYS-01"))[1]
