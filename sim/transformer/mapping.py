"""Maps one SAP Universal Journal document (ACDOCA lines) to FinSight JournalEntry records.

The transformer calls `map_document` only for documents that passed the data quality rules.
The field mapping is specified in mappings/MAP_All_Domains_v1.md (rules MAP-GL-001 to MAP-GL-024).
"""
from __future__ import annotations

from decimal import Decimal

from sim.common.reference_data import (
    COA, DOC_TYPE_MAP, GST_KTOSL, INPUT_TAX_CODES, TRANSFORM_VERSION, tenant_for,
)
from sim.common.transforms import (
    CURRENCY_DECIMALS, alpha_out, document_key, fiscal_period_to_calendar, idempotency_key, line_key,
    round_amount, sap_date_to_iso,
)
from sim.contracts import JournalEntry
from sim.transformer.dq import Finding

_GST_COMPONENTS = ("cgst", "sgst", "igst", "utgst", "cess")


def _amount(value: str, currency: str) -> str:
    """Amount as SAP calculated it, rounded half-even to the currency's decimals.

    Currencies without a known number of decimals are rounded like INR (2 decimals).
    """
    rounding_currency = currency if currency in CURRENCY_DECIMALS else "INR"
    return f"{round_amount(Decimal(value), rounding_currency)}"


def _optional(value: str | None) -> str | None:
    """Trimmed text, or None when empty."""
    return (value or "").strip() or None


def _gst_block(line: dict, components: dict[str, Decimal]) -> dict:
    """GST details for the base line of a tax group (taxable value and the header's tax components)."""
    return {
        "taxCode": line["MWSKZ"],
        "taxableValue": f"{abs(Decimal(line['HSL'])):.2f}",
        **{name: f"{amount:.2f}" for name, amount in components.items()},
        "isItcEligible": line["MWSKZ"] in INPUT_TAX_CODES,
    }


def map_document(
    doc: dict, *, environment: str, batch_id: str, message_id: int, topic: str
) -> tuple[list[dict], list[Finding]]:
    """Map one raw document message to FinSight records.

    Returns the records ({idempotencyKey, changeType, journalEntry}, one per line) and WARN findings,
    for example an unmapped document type (ERR-MAP-018). Raises TransformationError or
    pydantic.ValidationError when a line cannot be mapped.
    """
    warnings: list[Finding] = []
    lines = sorted(doc["lines"], key=lambda line: line["DOCLN"])
    head = lines[0]
    company_code, fiscal_year = head["RBUKRS"], head["GJAHR"]
    document_id = document_key(company_code, fiscal_year, head["BELNR"])
    tenant = tenant_for(company_code, environment)
    fiscal_period = fiscal_period_to_calendar(int(fiscal_year), int(head["POPER"]))

    document_type = DOC_TYPE_MAP.get(head["BLART"])
    if document_type is None:
        document_type = "OTHER"
        warnings.append(Finding("DQ-018", "ERR-MAP-018", "WARN", f"BLART {head['BLART']} not in doc_type_map",
                                "BLART", value=head["BLART"]))

    # STBLG / STJAH: number and fiscal year of the document this one reverses
    is_reversal = head.get("XREVERSING") == "X"
    reversed_document_id = None
    if is_reversal and (head.get("STBLG") or "").strip():
        reversed_document_id = document_key(company_code, head.get("STJAH") or fiscal_year, head["STBLG"])

    gst_components = {name: Decimal(head.get(f"ZZ_{name.upper()}_HSL") or "0") for name in _GST_COMPONENTS}
    has_gst = any(amount != 0 for amount in gst_components.values())

    records: list[dict] = []
    for line in lines:
        # Lines without an SAP line item number (BUZEI "000") use the ACDOCA line number DOCLN
        item = line.get("BUZEI") or "000"
        if item != "000":
            line_id = line_key(company_code, fiscal_year, head["BELNR"], item)
        else:
            line_id = f"{document_id}-{line['DOCLN']}"
        account = alpha_out(line["RACCT"]) or "0"
        account_key = (line.get("KTOSL") or "").strip()  # set on tax lines (GST component)
        tax_component = GST_KTOSL.get(account_key)
        # The GST block goes on the base line of the tax group: a G/L line with a tax code, not a tax line
        is_gst_base_line = (has_gst and not account_key and (line.get("MWSKZ") or "").strip()
                            and line.get("KOART") == "S")
        gst = _gst_block(line, gst_components) if is_gst_base_line else None
        entry = {
            "tenantId": tenant,
            "companyCode": company_code,
            "documentId": document_id,
            "lineItemId": line_id,
            "postingDate": sap_date_to_iso(line["BUDAT"]),
            "documentDate": sap_date_to_iso(line["BLDAT"]),
            "fiscalYear": fiscal_period.fiscalYear,
            "fiscalPeriod": fiscal_period.fiscalPeriod,
            "isSpecialPeriod": fiscal_period.isSpecialPeriod,
            "adjustmentPeriod": fiscal_period.adjustmentPeriod,
            "calendarYear": fiscal_period.calendarYear,
            "calendarMonth": fiscal_period.calendarMonth,
            "documentType": document_type,
            "isReversal": is_reversal,
            "isReversed": line.get("XREVERSED") == "X",
            "reversedDocumentId": reversed_document_id,
            "glAccount": account,
            "accountClass": COA[account][0],
            # SAP DRCRK: S = debit, H = credit
            "debitCreditIndicator": "DEBIT" if line["DRCRK"] == "S" else "CREDIT",
            "isNegativePosting": line.get("XNEGP") == "X",
            "amountLC": _amount(line["HSL"], line["RHCUR"]),
            "amountTC": _amount(line["WSL"], line["RWCUR"]),
            "amountGC": _amount(line["KSL"], line["RKCUR"]),
            "localCurrency": line["RHCUR"],
            "transactionCurrency": line["RWCUR"],
            "groupCurrency": line["RKCUR"],
            "costCentre": (alpha_out(line.get("KOSTL")) or None),
            "profitCentre": (alpha_out(line.get("PRCTR")) or None),
            "segment": _optional(line.get("SEGMENT")),
            "tradingPartner": _optional(line.get("RASSC")),
            "taxComponent": tax_component.upper() if tax_component else None,
            "gst": gst,
            "lineage": {
                "sapDocumentNumber": line["BELNR"],
                "companyCode": company_code,
                "fiscalYear": fiscal_year,
                "lineItem": item,
                "extractionBatchId": batch_id,
                "kafkaOffset": f"{topic}:0:{message_id}",
                "transformVersion": TRANSFORM_VERSION,
                "finsightRecordId": None,
                "sourceEndpoint": "SRC-001",
                "sourceObject": "ACDOCA",
                "extractedAt": doc.get("extractedAt"),
            },
        }
        # Fail here rather than at FinSight if the entry does not match the destination contract
        JournalEntry.model_validate(entry)
        records.append({
            "idempotencyKey": idempotency_key("gl", line_id, line["ZZ_CHANGE_SEQ"]),
            "changeType": "UPSERT" if line.get("ODQ_CHANGEMODE", "C") != "D" else "DELETE",
            "journalEntry": entry,
        })
    return records, warnings
