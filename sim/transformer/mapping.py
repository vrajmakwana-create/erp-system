"""SAP Universal Journal line -> FinSight JournalEntry, following MAP-GL-001..024 (mappings/MAP_All_Domains_v1.md)."""
from __future__ import annotations

from decimal import Decimal

from sim.common.reference_data import (
    COA, DOC_TYPE_MAP, GST_KTOSL, INPUT_TAX_CODES, TRANSFORM_VERSION, tenant_for,
)
from sim.common.transforms import (
    document_key, fiscal_period_to_calendar, idempotency_key, line_key, round_amount, sap_date_to_iso,
)
from sim.contracts import JournalEntry
from sim.transformer.dq import Finding


def _alpha_out(v: str | None) -> str | None:
    v = (v or "").strip()
    if not v:
        return None
    return v.lstrip("0") or "0"


def _amount(v: str, currency: str) -> str:
    # MAP-GL-005/006/017: carried as SAP calculated them, rounded half-even to the currency's minor units
    return f"{round_amount(Decimal(v), currency if currency in ('INR', 'USD', 'EUR', 'GBP', 'JPY', 'KWD', 'BHD') else 'INR')}"


def map_document(doc: dict, *, environment: str, batch_id: str, message_id: int, topic: str) -> tuple[list[dict], list[Finding]]:
    """Return FinSight records ({idempotencyKey, changeType, journalEntry}) for one raw document message,
    plus WARN findings (for example an unmapped document type, ERR-MAP-018)."""
    warnings: list[Finding] = []
    lines = sorted(doc["lines"], key=lambda r: r["DOCLN"])
    head = lines[0]
    bukrs, gjahr = head["RBUKRS"], head["GJAHR"]
    doc_id = document_key(bukrs, gjahr, head["BELNR"])  # MAP-GL-001
    tenant = tenant_for(bukrs, environment)  # MAP-GL-014
    fp = fiscal_period_to_calendar(int(gjahr), int(head["POPER"]))  # MAP-GL-011/015/016
    doc_type = DOC_TYPE_MAP.get(head["BLART"])  # MAP-GL-012
    if doc_type is None:
        doc_type = "OTHER"
        warnings.append(Finding("DQ-018", "ERR-MAP-018", "WARN", f"BLART {head['BLART']} not in doc_type_map",
                                "BLART", value=head["BLART"]))
    is_reversal = head.get("XREVERSING") == "X"
    reversed_doc = (document_key(bukrs, head.get("STJAH") or gjahr, head["STBLG"])
                    if is_reversal and (head.get("STBLG") or "").strip() else None)  # MAP-GL-020
    gst_comp = {c: Decimal(head.get(f"ZZ_{c.upper()}_HSL") or "0") for c in ("cgst", "sgst", "igst", "utgst", "cess")}
    has_gst = any(v != 0 for v in gst_comp.values())

    records: list[dict] = []
    for ln in lines:
        buzei = ln.get("BUZEI") or "000"
        line_id = line_key(bukrs, gjahr, head["BELNR"], buzei) if buzei != "000" else \
            f"{doc_id}-{ln['DOCLN']}"  # MAP-GL-013
        acct = _alpha_out(ln["RACCT"]) or "0"
        ktosl = (ln.get("KTOSL") or "").strip()
        component = GST_KTOSL.get(ktosl)
        base_line = has_gst and not ktosl and (ln.get("MWSKZ") or "").strip() and ln.get("KOART") == "S"
        gst = None
        if base_line:  # MAP-GL-021/022: GST block on the base line of the tax group
            gst = {"taxCode": ln["MWSKZ"], "taxableValue": f"{abs(Decimal(ln['HSL'])):.2f}",
                   **{c: f"{v:.2f}" for c, v in gst_comp.items()},
                   "isItcEligible": ln["MWSKZ"] in INPUT_TAX_CODES}
        entry = {
            "tenantId": tenant,
            "companyCode": bukrs,
            "documentId": doc_id,
            "lineItemId": line_id,
            "postingDate": sap_date_to_iso(ln["BUDAT"]),  # MAP-GL-002
            "documentDate": sap_date_to_iso(ln["BLDAT"]),  # MAP-GL-003
            "fiscalYear": fp.fiscalYear,
            "fiscalPeriod": fp.fiscalPeriod,
            "isSpecialPeriod": fp.isSpecialPeriod,
            "adjustmentPeriod": fp.adjustmentPeriod,
            "calendarYear": fp.calendarYear,
            "calendarMonth": fp.calendarMonth,
            "documentType": doc_type,
            "isReversal": is_reversal,
            "isReversed": ln.get("XREVERSED") == "X",
            "reversedDocumentId": reversed_doc,
            "glAccount": acct,  # MAP-GL-004
            "accountClass": COA[acct][0],  # MAP-GL-023
            "debitCreditIndicator": "DEBIT" if ln["DRCRK"] == "S" else "CREDIT",  # MAP-GL-018
            "isNegativePosting": ln.get("XNEGP") == "X",
            "amountLC": _amount(ln["HSL"], ln["RHCUR"]),
            "amountTC": _amount(ln["WSL"], ln["RWCUR"]),
            "amountGC": _amount(ln["KSL"], ln["RKCUR"]),
            "localCurrency": ln["RHCUR"],  # MAP-GL-007
            "transactionCurrency": ln["RWCUR"],  # MAP-GL-008
            "groupCurrency": ln["RKCUR"],
            "costCentre": _alpha_out(ln.get("KOSTL")),  # MAP-GL-009
            "profitCentre": _alpha_out(ln.get("PRCTR")),  # MAP-GL-010
            "segment": (ln.get("SEGMENT") or "").strip() or None,  # MAP-GL-019
            "tradingPartner": (ln.get("RASSC") or "").strip() or None,  # MAP-GL-024
            "taxComponent": component.upper() if component else None,
            "gst": gst,
            "lineage": {
                "sapDocumentNumber": ln["BELNR"], "companyCode": bukrs, "fiscalYear": gjahr,
                "lineItem": buzei, "extractionBatchId": batch_id, "kafkaOffset": f"{topic}:0:{message_id}",
                "transformVersion": TRANSFORM_VERSION, "finsightRecordId": None, "sourceEndpoint": "SRC-001",
                "sourceObject": "ACDOCA", "extractedAt": doc.get("extractedAt"),
            },
        }
        JournalEntry.model_validate(entry)  # contract check: output must satisfy the DST-001 schema
        records.append({
            "idempotencyKey": idempotency_key("gl", line_id, ln["ZZ_CHANGE_SEQ"]),
            "changeType": "UPSERT" if ln.get("ODQ_CHANGEMODE", "C") != "D" else "DELETE",
            "journalEntry": entry,
        })
    return records, warnings
