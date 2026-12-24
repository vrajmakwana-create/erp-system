# MAP_All_Domains_v1 - Field Mapping Specification (SAP S/4HANA -> Zetheta FinSight)

| Item | Value |
|---|---|
| Document ID | MAP-ALL-v1 (annex to D3) |
| Title | Field Mapping Specification, all 12 domains |
| Version | v1.0 (transformVersion `1.0.0`) |
| Date | Project Day 7 |
| Author | `Vinet Kakadea` |
| Status | Draft for design review |
| Companion files | `mappings/MAP_All_Domains_v1.xlsx` (same content, one sheet per domain + Summary + Lookups); `docs/D3_Data_Transformation_Specification_v1.md` (rules and algorithms referenced as "D3 s.N"); `docs/D5_Reconciliation_and_Data_Quality_v1.md` (DQ-xxx rules) |

## 1. How to read this file

- One row per target field or tightly coupled field group (for example `fiscalPeriod` + `isSpecialPeriod` + `adjustmentPeriod`). Each row has one owner rule set and one test.
- Source gives the SAP table field (Appendix A) and the CDS element the Extraction Agent actually reads. Views marked `custom Z_*` are client-specific and need ABAP development (listed in D9 technical handoff).
- Target fields use FinSight request objects in camelCase (`journalEntry.*`, `payable.*`, ...). Nested blocks use dot notation (`gst.cgst`, `hierarchy.level1`, `lineage.*`).
- Pseudo-functions: `ALPHA_OUT`, `FORMAT`, `LOOKUP`, `convert()`, `ROUND_HALF_EVEN` are defined in D3 s.3 and common rules below.
- Error handling cites Appendix J codes (ERR-MAP-001..006) and the D4 registry extensions ERR-MAP-007..023 (ERR-MAP-016..022 were introduced by this mapping and are marked `*` in Lookups L-12; D4 section 3.2 holds the master registry). DQ-xxx rules are in D5 s.10.
- MAP-GL-001..012 reuse the Appendix C rows, with two corrections: ACDOCA's cost centre field is `RCNTR` (Appendix A/C label it KOSTL), and HSL is company code currency (INR), which equals group currency for Meridian; group currency is carried separately from KSL (MAP-GL-017).

## 2. Summary

| Domain | Source | Destination | Target object | Brief minimum | Mappings | ID range |
|---|---|---|---|---|---|---|
| GL General Ledger | SRC-001 | DST-001 | `journalEntry` | 12 | 24 | MAP-GL-001 .. MAP-GL-024 |
| AP Accounts Payable | SRC-002 | DST-002 | `payable` | 8 | 15 | MAP-AP-001 .. MAP-AP-015 |
| AR Accounts Receivable | SRC-003 | DST-003 | `receivable` | 8 | 16 | MAP-AR-001 .. MAP-AR-016 |
| CC Cost Centre | SRC-004 | DST-004 | `costCentre` | 6 | 10 | MAP-CC-001 .. MAP-CC-010 |
| PC Profit Centre | SRC-005 | DST-005 | `profitCentre` | 4 | 7 | MAP-PC-001 .. MAP-PC-007 |
| ML Material Ledger | SRC-006 | DST-006 | `materialValuation` | 5 | 9 | MAP-ML-001 .. MAP-ML-009 |
| PO Purchase Orders | SRC-007 | DST-007 | `purchaseOrder` | 4 | 10 | MAP-PO-001 .. MAP-PO-010 |
| SO Sales Orders | SRC-008 | DST-008 | `salesOrder` | 3 | 9 | MAP-SO-001 .. MAP-SO-009 |
| FA Fixed Assets | SRC-009 | DST-009 | `fixedAsset` | 3 | 8 | MAP-FA-001 .. MAP-FA-008 |
| BNK Bank Statements | SRC-010 | DST-010 | `bankTransaction` | 3 | 9 | MAP-BNK-001 .. MAP-BNK-009 |
| BUD Budget vs Actual | SRC-011 | DST-011 | `budgetActual` | - | 4 | MAP-BUD-001 .. MAP-BUD-004 |
| INV Inventory | SRC-012 | DST-012 | `inventoryPosition` | - | 4 | MAP-INV-001 .. MAP-INV-004 |
| **Total** | | | | **50** | **125** | |

## 3. Common rules (apply to every mapping)

| Rule | Topic | Definition |
|---|---|---|
| CR-01 | Tenant routing | tenantId = tenant_map(companyCode); non-prod adds '-SBX'. Every object carries companyCode and tenantId. |
| CR-02 | Lineage block | lineage.sapDocumentNumber (SAP document/object number in SAP internal format, e.g. BELNR '0100004711', EBELN, VBELN, KOSTL), companyCode, fiscalYear (GJAHR or null), lineItem (BUZEI/EBELP/POSNR or null), extractionBatchId (BATCH-...), kafkaOffset ('{topic}:{partition}:{offset}' of raw message), transformVersion (e.g. '1.0.0'), finsightRecordId (null in request; filled from FinSight response into audit store). |
| CR-03 | Dates | SAP DATS YYYYMMDD -> 'YYYY-MM-DD'; '00000000' or blank -> null; times combined with '+05:30'. |
| CR-04 | ALPHA conversion | ALPHA_OUT(x): if x is all digits, strip leading zeros (all-zero -> '0'); else TRIM only. ALPHA_IN used when calling SAP by key. |
| CR-05 | Amounts | Decimal arithmetic only (Python Decimal), never float. Serialised as JSON number with fixed scale written from Decimal (no binary float anywhere). SAP sign kept; ROUND_HALF_EVEN only at serialise. |
| CR-06 | Currency | UPPER(TRIM()); ISO 4217 lookup; minor units per ISO 4217 (JPY 0, KWD 3); TCURX shift if a source returns internal format. |
| CR-07 | Text | UTF-8, Unicode NFC, strip C0/C1 control characters, truncate by code points, never transliterate. |
| CR-08 | Idempotency | Idempotency-Key = SHA-256('S4H\|{domain}\|{businessKey}\|{changeSeq}'), changeSeq per D3 s.10. |

## 4. GL - General Ledger (SRC-001 -> DST-001, `journalEntry`, topic `sap.raw.gl.v1`)

| Mapping ID | Source (table.field) | CDS element | Target field | Data type (src -> tgt) | Transformation rule | Validation rule | Error handling | Business context |
|---|---|---|---|---|---|---|---|---|
| MAP-GL-001 | ACDOCA.BELNR (+RBUKRS, GJAHR) | I_JournalEntryItem.AccountingDocument (+CompanyCode, FiscalYear) | journalEntry.documentId | CHAR10 (+CHAR4, NUMC4) -> string(30) | CONCAT(RBUKRS,'-',GJAHR,'-',LTRIM(BELNR,'0')); e.g. MC01-2025-100004711 | NOT NULL; regex ^[A-Z0-9]{2,6}-\d{4}-\d{1,10}$ | ERR-MAP-001 -> DLQ (DQ-001) | Composite business key (Appendix C). Input to Idempotency-Key and Kafka key {companyCode}\|{documentKey}. |
| MAP-GL-002 | ACDOCA.BUDAT | I_JournalEntryItem.PostingDate | journalEntry.postingDate | DATS(8) -> date (ISO 8601) | FORMAT(BUDAT,'YYYY-MM-DD') from SAP internal YYYYMMDD | NOT NULL; valid calendar date; within fiscal year +/- 1 month (DQ-014); not in future (DQ-015) | ERR-MAP-002 -> attempt fix, else DLQ; future date ERR-MAP-020 | Drives fiscal period and FX rate date. FinSight rejects non-ISO dates (INVALID_DATE_FORMAT). |
| MAP-GL-003 | BKPF.BLDAT (ACDOCA.BLDAT) | I_JournalEntryItem.DocumentDate | journalEntry.documentDate | DATS(8) -> date | FORMAT(BLDAT,'YYYY-MM-DD') | NOT NULL; documentDate <= postingDate + 30 days (DQ-016) | ERR-MAP-002 -> DLQ | Invoice/voucher date; used for GST return period cross-checks. |
| MAP-GL-004 | ACDOCA.RACCT | I_JournalEntryItem.GLAccount | journalEntry.glAccount | CHAR10 -> string(10) | ALPHA_OUT(RACCT) (LTRIM '0', keep '0' if all zeros); then LOOKUP coa_map(KTOPL='MCOA', saknr) -> FinSight account code | Must exist in target chart of accounts mapping (DQ-017) | ERR-MAP-009 -> business exception queue (GL owner); CLS-DQ-02 | Chart of accounts alignment (A6). Unmapped accounts block only the affected document. |
| MAP-GL-005 | ACDOCA.HSL | I_JournalEntryItem.AmountInCompanyCodeCurrency | journalEntry.amountLC | CURR(23,2) -> decimal(17,2) | DECIMAL(HSL,2) as extracted, SAP sign kept (debit +, credit -). No re-conversion. Company code currency = INR (equals group currency for Meridian) | NOT NULL; range -999999999.99..999999999.99 (DQ-012); sign matches debitCreditIndicator (DQ-023) | ERR-MAP-001 / ERR-MAP-011 (overflow) -> DLQ | Primary reporting amount; feeds SUM(debit)=SUM(credit) check (DQ-022) and batch checksum. |
| MAP-GL-006 | ACDOCA.WSL | I_JournalEntryItem.AmountInTransactionCurrency | journalEntry.amountTC | CURR(23,2) -> decimal(17,2) | DECIMAL(WSL, minor units of RWCUR per TCURX/ISO 4217); sign as SAP | NOT NULL; same range as amountLC; sign(amountTC) = sign(amountLC) unless one is 0 | ERR-MAP-001 -> DLQ | Original document currency for USD/EUR imports and exports. |
| MAP-GL-007 | ACDOCA.RHCUR | I_JournalEntryItem.CompanyCodeCurrency | journalEntry.localCurrency | CUKY(5) -> string(3) | Direct; UPPER(TRIM()); expected 'INR' for MC01-MC03 | Valid ISO 4217 3-letter code (DQ-006); must equal T001.WAERS of company code | ERR-MAP-004 -> typo table (RS, INR. -> INR) else DLQ | Currency of amountLC. |
| MAP-GL-008 | ACDOCA.RWCUR | I_JournalEntryItem.TransactionCurrency | journalEntry.transactionCurrency | CUKY(5) -> string(3) | Direct; UPPER(TRIM()) | Valid ISO 4217 (DQ-006) | ERR-MAP-004 -> typo table else DLQ | Currency of amountTC. |
| MAP-GL-009 | ACDOCA.RCNTR (Appendix A/C label: KOSTL) | I_JournalEntryItem.CostCenter | journalEntry.costCentre | CHAR10 -> string(10), nullable | IF blank THEN null ELSE ALPHA_OUT(RCNTR); validate against costCentre master valid on postingDate | If present, must exist in target cost centre dimension with validFrom <= postingDate <= validTo (DQ-018) | ERR-MAP-003 -> park 2 cycles + on-demand CC sync, then business exception queue | Cost allocation analytics by department and plant. |
| MAP-GL-010 | ACDOCA.PRCTR | I_JournalEntryItem.ProfitCenter | journalEntry.profitCentre | CHAR10 -> string(10), nullable | IF blank THEN null ELSE ALPHA_OUT(PRCTR); validate against profitCentre master | If present, must exist in target profit centre dimension (DQ-019) | ERR-MAP-013 -> park + on-demand sync, then business exception queue | Segment and profitability reporting. |
| MAP-GL-011 | ACDOCA.POPER (BKPF.MONAT) | I_JournalEntryItem.FiscalPeriod | journalEntry.fiscalPeriod, journalEntry.isSpecialPeriod, journalEntry.adjustmentPeriod | NUMC3 -> integer, boolean, integer | p = INT(POPER); IF p<=12: fiscalPeriod=p, isSpecialPeriod=false, adjustmentPeriod=null; IF 13<=p<=16: fiscalPeriod=12, isSpecialPeriod=true, adjustmentPeriod=p | Range 1..16 (DQ-013); isSpecialPeriod <=> adjustmentPeriod not null (DQ-024) | ERR-MAP-012 -> DLQ | FY variant V3 (Apr-Mar). Year-end audit adjustments in 13-16 must stay visible as such. |
| MAP-GL-012 | BKPF.BLART + BKPF.STBLG | I_JournalEntryItem.AccountingDocumentType, IsReversal | journalEntry.documentType, journalEntry.isReversal | CHAR2 -> enum, boolean | documentType = LOOKUP doc_type_map(BLART) (Lookups L-03); isReversal = (ACDOCA.XREVERSING='X' OR BKPF.STBLG not blank AND document is the reversing one) | Must map to valid FinSight documentType enum | Unmapped BLART: ERR-MAP-018 -> documentType='OTHER' + warn ticket | Document type drives processing rules in target (A6). |
| MAP-GL-013 | ACDOCA.BUZEI (fallback ACDOCA.DOCLN) | I_JournalEntryItem.AccountingDocumentItem / LedgerGLLineItem | journalEntry.lineItemId | NUMC3 / CHAR6 -> string(40) | IF BUZEI<>'000' THEN CONCAT(documentId,'-',BUZEI) ELSE CONCAT(documentId,'-',DOCLN) (lines without BSEG item, e.g. CO-only) | NOT NULL; unique within batch and target (DQ-029) | ERR-MAP-019 duplicate -> keep highest changeSeq; ERR-MAP-001 -> DLQ | Line-level business key {BUKRS}-{GJAHR}-{BELNR}-{BUZEI}; lineage.lineItem. |
| MAP-GL-014 | ACDOCA.RBUKRS | I_JournalEntryItem.CompanyCode | journalEntry.companyCode, journalEntry.tenantId | CHAR4 -> string(4), string(20) | companyCode = RBUKRS; tenantId = LOOKUP tenant_map(RBUKRS) (MC01->TNT-MER-MC01, MC02->TNT-MER-MC02, MC03->TNT-MER-MC03; '-SBX' suffix in non-prod) | RBUKRS in tenant_map (DQ-021); tenantId equals path tenant of DST call | ERR-MAP-008 -> halt this company code (CLS-PRM-03), alert P2 | Multi-company-code tenant routing (A6). Prevents cross-tenant contamination (TST-FNC-004). |
| MAP-GL-015 | ACDOCA.GJAHR | I_JournalEntryItem.FiscalYear | journalEntry.fiscalYear | NUMC4 -> string(9) | CONCAT('FY',GJAHR,'-',RIGHT(GJAHR+1,2)); 2025 -> 'FY2025-26' | regex ^FY\d{4}-\d{2}$; GJAHR in [current-2, current+1] | ERR-MAP-012 -> DLQ | Indian FY label used by finance team and auditors. |
| MAP-GL-016 | ACDOCA.POPER + GJAHR | FiscalPeriod + FiscalYear | journalEntry.calendarYear, journalEntry.calendarMonth | NUMC3+NUMC4 -> integer, integer | p<=9: month=p+3, year=GJAHR; 10<=p<=12: month=p-9, year=GJAHR+1; p>=13: month=3, year=GJAHR+1 | For p<=12: (calendarYear, calendarMonth) = (YEAR(postingDate), MONTH(postingDate)) (DQ-024) | Mismatch: ERR-MAP-012 -> warn + business exception | Fiscal-to-calendar mapping for CFO month views (Lookups L-01). |
| MAP-GL-017 | ACDOCA.KSL + RKCUR | AmountInGlobalCurrency + GlobalCurrency | journalEntry.amountGC, journalEntry.groupCurrency | CURR(23,2), CUKY -> decimal(17,2), string(3) | DECIMAL(KSL,2) as extracted; groupCurrency = RKCUR ('INR') | NOT NULL; Meridian: amountGC = amountLC (both INR) else warn | ERR-MAP-001 -> DLQ | Group reporting currency; checks future non-INR entities. |
| MAP-GL-018 | ACDOCA.DRCRK | I_JournalEntryItem.DebitCreditCode | journalEntry.debitCreditIndicator, journalEntry.isNegativePosting | CHAR1 -> enum, boolean | 'S' -> 'DEBIT'; 'H' -> 'CREDIT'; isNegativePosting = (BSEG.XNEGP='X') (negative posting keeps side, flips sign) | NOT NULL; DEBIT => amountLC >= 0, CREDIT => amountLC <= 0 unless isNegativePosting (DQ-023) | ERR-MAP-001 (null) -> DLQ; sign mismatch ERR-MAP-010 -> whole document to business exception queue | Appendix D control totals split by DEBIT/CREDIT. |
| MAP-GL-019 | ACDOCA.SEGMENT | I_JournalEntryItem.Segment | journalEntry.segment | CHAR10 -> string(10), nullable | TRIM; blank -> derive from profitCentre.segment (MAP-PC-004) | If present must exist in segment list (Lookups L-09) | ERR-MAP-018 -> warn | Ind AS 108 segment reporting. |
| MAP-GL-020 | BKPF.STBLG + STJAH, ACDOCA.XREVERSED/XREVERSING | ReversalReferenceDocument, IsReversed | journalEntry.reversedDocumentId, journalEntry.isReversed | CHAR10+NUMC4 -> string(30), boolean | On reversing doc: reversedDocumentId = CONCAT(BUKRS,'-',STJAH,'-',LTRIM(STBLG,'0')); on original: isReversed=true (sent as update with new changeSeq) | If isReversal=true then reversedDocumentId NOT NULL and its lines sum to -1 x original | ERR-MAP-021 (original unknown) -> park 2 cycles then business exception | Reversals are new documents (never deletes). Audit trail per Companies Act s.128. |
| MAP-GL-021 | BSET.HWSTE + BSET.KSCHL/KTOSL (join BUKRS,BELNR,GJAHR,TXGRP) | custom Z_C_JOURNALENTRYTAX (on BSET) | journalEntry.gst.cgst, gst.sgst, gst.igst, gst.utgst, gst.cess | CURR(13,2) -> decimal(17,2) each | On the base line of each tax group: gst.<c> = SUM(ABS(HWSTE)) WHERE LOOKUP gst_map(KSCHL/KTOSL)=c (Lookups L-04); components never netted or merged; non-tax lines without tax group: gst=null | Components >= 0; IGST not combined with CGST/SGST/UTGST in one tax group (DQ-025); SUM(deductible gst) = SUM(tax-line amountLC) per document (DQ-026) | ERR-MAP-015 -> business exception (tax team) | GST preservation constraint: CGST/SGST/IGST/UTGST/Cess carried separately for ITC and GSTR analytics. |
| MAP-GL-022 | BSET.MWSKZ, BSET.HWBAS, ACDOCA.KTOSL | TaxCode, TransactionTypeDetermination | journalEntry.gst.taxCode, gst.taxableValue, gst.isItcEligible, journalEntry.taxComponent | CHAR2, CURR, CHAR3 -> string, decimal, boolean, enum | taxCode=MWSKZ; taxableValue=SUM(ABS(HWBAS)) per tax group (once); isItcEligible = NOT(KTOSL in non-deductible keys e.g. NVV); on tax lines taxComponent = LOOKUP gst_map(KTOSL) else null | taxCode exists in T007A for country IN; taxableValue >= 0 | ERR-MAP-018 -> warn | Blocked ITC (CGST Act s.17(5)) is visible separately from creditable GST. |
| MAP-GL-023 | SKA1.GLACCOUNT_TYPE + coa_map.class | I_GLAccountInChartOfAccounts.GLAccountType | journalEntry.accountClass | CHAR1 -> enum | LOOKUP coa_map(RACCT).class -> ASSET, LIABILITY, EQUITY, REVENUE, EXPENSE (GLACCOUNT_TYPE X=balance sheet split by account group; P/N=P&L) | NOT NULL when glAccount mapped | ERR-MAP-009 -> business exception | Account-level classification for P&L/BS views (A6 chart of accounts). |
| MAP-GL-024 | ACDOCA.RASSC | I_JournalEntryItem.PartnerCompany | journalEntry.tradingPartner | CHAR6 -> string(6), nullable | TRIM; blank -> null | If present must be a group company in T880 | ERR-MAP-018 -> warn | Intercompany elimination: partner entries matched across MC01-MC03 tenants. |

## 5. AP - Accounts Payable (SRC-002 -> DST-002, `payable`, topic `sap.raw.ap.v1`)

| Mapping ID | Source (table.field) | CDS element | Target field | Data type (src -> tgt) | Transformation rule | Validation rule | Error handling | Business context |
|---|---|---|---|---|---|---|---|---|
| MAP-AP-001 | BSIK/BSAK.BUKRS, GJAHR, BELNR, BUZEI | I_OperationalAcctgDocItem (FinancialAccountType='K'): CompanyCode, FiscalYear, AccountingDocument, AccountingDocumentItem | payable.payableId | CHAR4+NUMC4+CHAR10+NUMC3 -> string(40) | CONCAT(BUKRS,'-',GJAHR,'-',LTRIM(BELNR,'0'),'-',BUZEI) | NOT NULL; unique (DQ-029) | ERR-MAP-001 -> DLQ | Open item business key; joins payable to its journalEntry lines. |
| MAP-AP-002 | BSIK.LIFNR | Supplier | payable.vendorId | CHAR10 -> string(10) | ALPHA_OUT(LIFNR) | NOT NULL; must exist in vendor master cache (DQ-020) | ERR-MAP-021 -> park + on-demand I_Supplier read, then business exception | Vendor dimension for spend and DPO analytics. |
| MAP-AP-003 | LFA1.NAME1 (+NAME2) | I_Supplier.SupplierName | payable.vendorName | CHAR35 -> string(140) UTF-8 | Enrichment from vendor cache: NFC(TRIM(CONCAT_WS(' ',NAME1,NAME2))); remove control chars; keep Devanagari/Gujarati/Tamil script | NOT NULL; valid UTF-8 (DQ-039) | ERR-MAP-001 -> default 'UNKNOWN VENDOR' + warn | Vendor enrichment (Day 6). Regional plants hold local-script names. |
| MAP-AP-004 | LFA1.STCD3 | I_Supplier.TaxNumber3 | payable.vendorGstin, payable.gstinStatus | CHAR18 -> string(15), enum | g = UPPER(REPLACE(TRIM(STCD3),' ','')); IF g matches ^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$ AND checksum ok -> VALID; blank AND vendor unregistered (LFA1.KTOKK in unregistered groups) -> NOT_REGISTERED; else vendorGstin=null, gstinStatus='INVALID_QUARANTINED' | Regex (DQ-007); mod-36 check digit (DQ-008); state code (DQ-011); PAN match (DQ-010) | ERR-MAP-016 -> vendor record quarantined, AP notified; open items still loaded with flag (D3 s.12) | Case study 3: about 15% of vendors fail GSTIN validation; pipeline must not stop. |
| MAP-AP-005 | LFA1.J_1IPANNO (India localisation) | I_Supplier extension field (custom ZZ1_PAN, to confirm) | payable.vendorPan | CHAR40 -> string(10), nullable | UPPER(TRIM()); IF gstinStatus=VALID and PAN blank -> derive SUBSTR(gstin,3,10) | regex ^[A-Z]{5}[0-9]{4}[A-Z]$ (DQ-009); = SUBSTR(gstin,3,10) (DQ-010) | ERR-MAP-016 -> quarantine with GSTIN workflow | TDS (s.194Q/194C) analytics; PAN links GSTINs of one legal entity. |
| MAP-AP-006 | LFA1.REGIO + LFA1.LAND1 | I_Supplier.Region, Country | payable.vendorStateCode, payable.vendorCountry | CHAR3, CHAR3 -> string(2), string(2) | vendorCountry = LAND1 (ISO 3166-1 alpha-2); vendorStateCode = LOOKUP gst_state(REGIO) e.g. 13->27 Maharashtra (Lookups L-08); foreign vendor -> '97' not used, null | If gstin VALID: SUBSTR(gstin,1,2) = vendorStateCode (DQ-011) | Mismatch: ERR-MAP-016 -> quarantine | Inter- vs intra-state supply drives IGST vs CGST+SGST. |
| MAP-AP-007 | BSIK.BUDAT, BLDAT | PostingDate, DocumentDate | payable.postingDate, payable.documentDate | DATS -> date | FORMAT(x,'YYYY-MM-DD') | NOT NULL; documentDate <= postingDate + 30 days (DQ-016) | ERR-MAP-002 -> DLQ | Invoice date for MSME 45-day rule and ageing. |
| MAP-AP-008 | BSIK.ZFBDT, ZBD1T, ZBD2T, ZBD3T, ZTERM | NetDueDate, DueCalculationBaseDate, PaymentTerms | payable.netDueDate, payable.paymentTerms | DATS, DEC3 -> date, string(4) | netDueDate = I_OperationalAcctgDocItem.NetDueDate if provided ELSE ZFBDT + (ZBD3T if >0 ELSE ZBD2T if >0 ELSE ZBD1T) days; credit memo without invoice ref (REBZG blank, SHKZG='S') -> ZFBDT; paymentTerms = ZTERM | netDueDate >= ZFBDT; NOT NULL | ERR-MAP-002 -> DLQ | Basis for ageing and cash-flow forecasting. |
| MAP-AP-009 | derived (netDueDate, asOfDate) | - | payable.daysPastDue, payable.ageingBucket, payable.asOfDate | -> integer, enum, date | asOfDate = extraction date (IST); d = asOfDate - netDueDate; bucket: d<0 'NOT_DUE'; 0-30 'D0_30'; 31-60 'D31_60'; 61-90 'D61_90'; 91-180 'D91_180'; >180 'D180_PLUS'. Open items re-aged by nightly 05:00 job | bucket consistent with d (DQ-027); cleared items -> bucket null | ERR-MAP-006 -> DLQ | Ageing buckets from net due date (Day 6, Lookups L-02). |
| MAP-AP-010 | BSIK.DMBTR + SHKZG | AmountInCompanyCodeCurrency, DebitCreditCode | payable.amountLC, payable.debitCreditIndicator, payable.localCurrency | CURR(13,2), CHAR1 -> decimal(17,2), enum, string(3) | amountLC = DMBTR * (IF SHKZG='H' THEN -1 ELSE 1); indicator S->DEBIT, H->CREDIT; localCurrency = T001.WAERS | NOT NULL; range (DQ-012) | ERR-MAP-001 -> DLQ | Vendor invoice = credit (negative). Subledger total ties to AP reconciliation accounts (D5 consistency). |
| MAP-AP-011 | BSIK.WRBTR, WAERS, KURSF | AmountInTransactionCurrency, TransactionCurrency, ExchangeRate | payable.amountTC, payable.transactionCurrency, payable.exchangeRate | CURR, CUKY, DEC9,5 -> decimal, string(3), decimal(12,5) | amountTC signed as amountLC; exchangeRate = ABS(KURSF) (negative KURSF = indirect quote -> 1/ABS); compare with TCURR M at BUDAT | ISO 4217 (DQ-006); \|exchangeRate / TCURR_M - 1\| <= 2% else warn | ERR-MAP-004; ERR-MAP-005 (no TCURR rate) -> stale flag | Import vendors (USD/EUR/JPY); TST-FNC-002 multi-currency. |
| MAP-AP-012 | BSET.HWSTE by KSCHL (join invoice doc) | custom Z_C_JOURNALENTRYTAX | payable.gst.cgst, gst.sgst, gst.igst, gst.utgst, gst.cess, gst.taxableValue | CURR -> decimal(17,2) | Per payable invoice document: SUM(ABS(HWSTE)) per component (Lookups L-04); taxableValue = SUM(ABS(HWBAS)); only on invoice/credit memo items (BLART KR/KG/RE) | DQ-025; components >= 0 | ERR-MAP-015 -> business exception | ITC at risk when vendor GSTIN invalid; components never netted. |
| MAP-AP-013 | BSAK.AUGDT, AUGBL (BSIK: blank) | ClearingDate, ClearingAccountingDocument | payable.clearingStatus, payable.clearingDate, payable.clearingDocumentId | DATS, CHAR10 -> enum, date, string(30) | IF AUGBL blank THEN 'OPEN' ELSE 'CLEARED'; clearingDate = FORMAT(AUGDT); clearingDocumentId = CONCAT(BUKRS,'-',AUGGJ,'-',LTRIM(AUGBL,'0')) | CLEARED => clearingDate NOT NULL and >= postingDate | ERR-MAP-002 -> DLQ | Clearing status decides open item reports (A6). P2P trace TST-FNC-007. |
| MAP-AP-014 | BSIK.ZLSPR | PaymentBlockingReason | payable.paymentBlock, payable.paymentBlockReason | CHAR1 -> boolean, string(1) | paymentBlock = (ZLSPR <> ''); reason = ZLSPR (T008 text via lookup) | reason in T008 values | ERR-MAP-018 -> warn | Blocked invoices (quality hold, GSTIN mismatch) excluded from payment forecast. |
| MAP-AP-015 | LFA1.J_1ISSIST (India localisation), LFC1.AKONT | I_Supplier extension; ReconciliationAccount | payable.vendorMsmeCategory, payable.reconciliationAccount | CHAR1, CHAR10 -> enum, string(10) | msme = LOOKUP msme_map(J_1ISSIST) -> MICRO, SMALL, MEDIUM, NONE; reconciliationAccount = ALPHA_OUT(AKONT) | AKONT exists in coa_map (DQ-017) | ERR-MAP-018 -> NONE + warn | MSMED Act s.15: payment within 45 days; overdue MSME dues are disallowed under Income Tax s.43B(h). |

## 6. AR - Accounts Receivable (SRC-003 -> DST-003, `receivable`, topic `sap.raw.ar.v1`)

| Mapping ID | Source (table.field) | CDS element | Target field | Data type (src -> tgt) | Transformation rule | Validation rule | Error handling | Business context |
|---|---|---|---|---|---|---|---|---|
| MAP-AR-001 | BSID/BSAD.BUKRS, GJAHR, BELNR, BUZEI | I_OperationalAcctgDocItem (FinancialAccountType='D') | receivable.receivableId | -> string(40) | CONCAT(BUKRS,'-',GJAHR,'-',LTRIM(BELNR,'0'),'-',BUZEI) | NOT NULL; unique (DQ-029) | ERR-MAP-001 -> DLQ | Open item business key. |
| MAP-AR-002 | BSID.KUNNR | Customer | receivable.customerId | CHAR10 -> string(10) | ALPHA_OUT(KUNNR) | NOT NULL; exists in customer cache | ERR-MAP-021 -> park + on-demand I_Customer read | Customer dimension for DSO. |
| MAP-AR-003 | KNA1.NAME1 (+NAME2) | I_Customer.CustomerName | receivable.customerName | CHAR35 -> string(140) UTF-8 | NFC(TRIM(CONCAT_WS(' ',NAME1,NAME2))) | NOT NULL; valid UTF-8 (DQ-039) | default 'UNKNOWN CUSTOMER' + warn | Customer enrichment. |
| MAP-AR-004 | KNA1.STCD3 | I_Customer.TaxNumber3 | receivable.customerGstin | CHAR18 -> string(15), nullable | UPPER(TRIM()); blank allowed for B2C/export customers | If present: regex + checksum (DQ-007, DQ-008) | ERR-MAP-016 -> warn (customer data not quarantined; GSTR-1 risk reported to AR) | B2B invoices need a valid buyer GSTIN for GSTR-1. |
| MAP-AR-005 | BSID.BUDAT, BLDAT | PostingDate, DocumentDate | receivable.postingDate, receivable.documentDate | DATS -> date | FORMAT(x,'YYYY-MM-DD') | NOT NULL (DQ-002) | ERR-MAP-002 -> DLQ | Invoice timing. |
| MAP-AR-006 | BSID.ZFBDT, ZBD1T-3T, ZTERM | NetDueDate, PaymentTerms | receivable.netDueDate, receivable.paymentTerms | DATS -> date | Same rule as MAP-AP-008 | NOT NULL | ERR-MAP-002 -> DLQ | Collections planning. |
| MAP-AR-007 | derived | - | receivable.daysPastDue, receivable.ageingBucket, receivable.asOfDate | -> integer, enum, date | Same buckets as MAP-AP-009 (NOT_DUE, D0_30, D31_60, D61_90, D91_180, D180_PLUS) | DQ-027 | ERR-MAP-006 -> DLQ | Receivable ageing; Ind AS 109 expected credit loss matrix uses these buckets. |
| MAP-AR-008 | BSID.DMBTR + SHKZG | AmountInCompanyCodeCurrency, DebitCreditCode | receivable.amountLC, receivable.debitCreditIndicator, receivable.localCurrency | CURR -> decimal(17,2) | amountLC = DMBTR * (IF SHKZG='H' THEN -1 ELSE 1) | NOT NULL; range (DQ-012) | ERR-MAP-001 -> DLQ | Customer invoice = debit (positive). |
| MAP-AR-009 | BSID.WRBTR, WAERS | AmountInTransactionCurrency, TransactionCurrency | receivable.amountTC, receivable.transactionCurrency | CURR, CUKY -> decimal, string(3) | Signed as amountLC; minor units per ISO 4217 | ISO 4217 (DQ-006) | ERR-MAP-004 | Export receivables in USD/EUR. |
| MAP-AR-010 | BSID.MANST | DunningLevel | receivable.dunningLevel | NUMC1 -> integer | INT(MANST); blank -> 0 | Range 0..9; <= max level of dunning procedure (T047A) | ERR-MAP-018 -> warn | Dunning level mapping (Day 6); collections escalation analytics. |
| MAP-AR-011 | BSID.MADAT, MANSP | LastDunningDate, DunningBlockingReason | receivable.lastDunningDate, receivable.dunningBlock | DATS, CHAR1 -> date, boolean | lastDunningDate = FORMAT(MADAT) or null if 00000000; dunningBlock = (MANSP <> '') | lastDunningDate <= asOfDate | ERR-MAP-002 -> null + warn | Disputed items with dunning block are excluded from collection KPIs. |
| MAP-AR-012 | UKMBP_CMS_SGM.CREDIT_LIMIT (+CREDIT_SGMNT, CURRENCY) | custom Z_C_CUSTOMERCREDIT (FSCM credit management) | receivable.creditLimit, receivable.creditSegment, fx.isStaleRate | CURR -> decimal(17,2) | Join on PARTNER = BP of KUNNR (CVI_CUST_LINK) and CREDIT_SGMNT mapped to BUKRS; convert to INR via TCURR M if segment currency <> INR | creditLimit >= 0; null allowed (no limit) | ERR-MAP-005 stale rate flag | Credit limit integration (Day 6). KNKK is obsolete in S/4HANA; FSCM tables apply. |
| MAP-AR-013 | derived: SUM(open amountLC per customer, credit segment) / creditLimit | - | receivable.creditExposure, receivable.creditUtilisationPct | -> decimal(17,2), decimal(7,2) | exposure = SUM(amountLC WHERE clearingStatus='OPEN'); pct = ROUND_HALF_EVEN(exposure*100/creditLimit,2); creditLimit null or 0 -> pct null | pct > 100 -> warn alert to AR (DQ-028) | Division guard; ERR-MAP-006 never raised for 0 | Customers over limit flagged on CFO dashboard. |
| MAP-AR-014 | BSAD.AUGDT, AUGBL | ClearingDate, ClearingAccountingDocument | receivable.clearingStatus, receivable.clearingDate, receivable.clearingDocumentId | -> enum, date, string | Same as MAP-AP-013 | CLEARED => clearingDate NOT NULL | ERR-MAP-002 -> DLQ | Cash application status. |
| MAP-AR-015 | BSID.VBELN; VBRP.AUBEL | BillingDocument; I_BillingDocumentItem.SalesDocument | receivable.billingDocumentId, receivable.salesOrderId | CHAR10 -> string(10), nullable | ALPHA_OUT(VBELN); salesOrderId from billing item reference (first item) | If present salesOrderId exists in salesOrder domain (consistency, D5) | ERR-MAP-021 -> warn | O2C trace sales order -> billing -> receivable. |
| MAP-AR-016 | BSET.HWSTE by KSCHL | custom Z_C_JOURNALENTRYTAX | receivable.gst.cgst, gst.sgst, gst.igst, gst.utgst, gst.cess, gst.taxableValue | CURR -> decimal(17,2) | As MAP-AP-012 for output tax (DR/DG documents) | DQ-025 | ERR-MAP-015 -> business exception | Output GST liability analytics; never netted. |

## 7. CC - Cost Centre (SRC-004 -> DST-004, `costCentre`, topic `sap.raw.costcentre.v1`)

| Mapping ID | Source (table.field) | CDS element | Target field | Data type (src -> tgt) | Transformation rule | Validation rule | Error handling | Business context |
|---|---|---|---|---|---|---|---|---|
| MAP-CC-001 | CSKS.KOSTL | I_CostCenter.CostCenter | costCentre.costCentreId | CHAR10 -> string(10) | ALPHA_OUT(KOSTL) | NOT NULL; unique per validity interval | ERR-MAP-001 -> DLQ | Same key used in journalEntry.costCentre (MAP-GL-009). |
| MAP-CC-002 | CSKS.KOKRS | ControllingArea | costCentre.controllingArea | CHAR4 -> string(4) | Direct | = 'MCCA' | ERR-MAP-018 -> DLQ | Single controlling area for MC01-MC03. |
| MAP-CC-003 | CSKT.KTEXT, LTEXT (SPRAS) | I_CostCenterText.CostCenterName, CostCenterDescription | costCentre.name, costCentre.description | CHAR20/CHAR40 -> string(40) UTF-8 | Pick SPRAS='E'; fallback first available language; NFC | name NOT NULL | ERR-MAP-001 -> default costCentreId + warn | Readable names in FinSight. |
| MAP-CC-004 | CSKS.DATAB, DATBI | ValidityStartDate, ValidityEndDate | costCentre.validFrom, costCentre.validTo | DATS -> date | FORMAT(); DATBI '99991231' -> '9999-12-31' | validFrom <= validTo (DQ-033); intervals per KOSTL not overlapping | ERR-MAP-002 -> DLQ | Time-dependent master data (SCD type 2 in FinSight). |
| MAP-CC-005 | CSKS.BUKRS | CompanyCode | costCentre.companyCode, costCentre.tenantId | CHAR4 -> string | tenantId = tenant_map(BUKRS) | DQ-021 | ERR-MAP-008 -> halt company code | Cost centre is pushed only to its company code's tenant. |
| MAP-CC-006 | CSKS.PRCTR | ProfitCenter | costCentre.profitCentre | CHAR10 -> string(10) | ALPHA_OUT(PRCTR) | Exists in profitCentre master (load order PC before CC) | ERR-MAP-013 -> business exception | Cost-to-profit centre derivation. |
| MAP-CC-007 | CSKS.KOSAR | CostCenterCategory | costCentre.category | CHAR1 -> enum | LOOKUP cc_category (Lookups L-05) -> PRODUCTION, SERVICE, ADMINISTRATION, SALES, R_AND_D, OTHER | Mapped value | ERR-MAP-018 -> OTHER + warn | Overhead vs production cost analysis (Fatima Al-Hassan). |
| MAP-CC-008 | CSKS.VERAK, CSKS.WERKS | CostCtrResponsiblePersonName, Plant | costCentre.responsiblePerson, costCentre.plant | CHAR20, CHAR4 -> string | TRIM; WERKS in PL01..PL07 else null | plant in plant list (Lookups L-10) | ERR-MAP-018 -> warn | Budget owner and plant attribution. |
| MAP-CC-009 | SETNODE/SETLEAF (SETCLASS '0101', SUBCLASS=KOKRS) from root TKA01.KHINR; CSKS.KHINR | custom Z_C_COSTCENTERHIERFLAT | costCentre.hierarchy.level1 .. level7, hierarchy.path, hierarchy.depth, hierarchy.isOrphan | CHAR24 -> string(24) x7, string(400), integer, boolean | Flatten per D3 s.6: walk root->leaf group; levelN = node SETNAME; fill-down last node into deeper columns; path = JOIN('/',nodes); leaf = CSKS.KHINR of the validity interval | No cycles; depth <= 7 (deeper: path kept, warn); every CC reachable (DQ-032) | ERR-MAP-017 cycle -> keep previous hierarchy version; orphan -> level1=root, level2='UNASSIGNED', isOrphan=true | Hierarchy flattening for dimensional analytics (TST-FNC-006, 7 levels). |
| MAP-CC-010 | CSKS.BKZKP, PKZKP | IsBlkdForPrimaryCostsPosting, IsBlkdForPlanPrimaryCosts | costCentre.isActualPostingBlocked, costCentre.isPlanPostingBlocked | CHAR1 -> boolean | = (x = 'X') | - | - | Blocked cost centres must not receive new postings; recon flags postings to blocked CCs. |

## 8. PC - Profit Centre (SRC-005 -> DST-005, `profitCentre`, topic `sap.raw.profitcentre.v1`)

| Mapping ID | Source (table.field) | CDS element | Target field | Data type (src -> tgt) | Transformation rule | Validation rule | Error handling | Business context |
|---|---|---|---|---|---|---|---|---|
| MAP-PC-001 | CEPC.PRCTR | I_ProfitCenter.ProfitCenter | profitCentre.profitCentreId | CHAR10 -> string(10) | ALPHA_OUT(PRCTR) | NOT NULL; unique per interval | ERR-MAP-001 -> DLQ | Key used in journalEntry.profitCentre. |
| MAP-PC-002 | CEPCT.KTEXT, LTEXT | I_ProfitCenterText.ProfitCenterName, ProfitCenterLongName | profitCentre.name, profitCentre.description | CHAR20/40 -> string(40) | SPRAS='E' fallback any; NFC | name NOT NULL | default id + warn | Readable names. |
| MAP-PC-003 | CEPC.DATAB, DATBI | ValidityStartDate, ValidityEndDate | profitCentre.validFrom, profitCentre.validTo | DATS -> date | As MAP-CC-004 | DQ-033 | ERR-MAP-002 -> DLQ | Time-dependent master. |
| MAP-PC-004 | CEPC.SEGMENT | Segment | profitCentre.segment | CHAR10 -> string(10) | TRIM; LOOKUP segment list (Lookups L-09) | NOT NULL for active PCs | ERR-MAP-018 -> 'UNASSIGNED' + warn | Segment reporting alignment (Day 6, Ind AS 108). |
| MAP-PC-005 | SETNODE/SETLEAF (SETCLASS '0106'), CEPC.KHINR | custom Z_C_PROFITCENTERHIERFLAT | profitCentre.hierarchy.level1 .. level7, hierarchy.path, hierarchy.depth | -> string x7, string, integer | Same algorithm as MAP-CC-009, root = standard PC hierarchy of MCCA | DQ-032 | ERR-MAP-017 | Profitability by business unit (Castings, Machining, Assemblies). |
| MAP-PC-006 | CEPC_BUKRS.BUKRS (CEPC.BUKRS) | I_ProfitCenterCompanyCode (to confirm) | profitCentre.companyCodes[], profitCentre.tenantId | CHAR4 -> array of string | Collect assigned company codes; publish one record per tenant | At least one assigned company code | ERR-MAP-008 | A PC can be assigned to more than one company code; each tenant receives its copy. |
| MAP-PC-007 | CEPC.VERAK, LOCK_IND | ProfitCtrResponsiblePersonName, IsBlocked | profitCentre.responsiblePerson, profitCentre.isLocked | CHAR20, CHAR1 -> string, boolean | TRIM; isLocked = (LOCK_IND='X') | - | - | Ownership and lock status. |

## 9. ML - Material Ledger (SRC-006 -> DST-006, `materialValuation`, topic `sap.raw.matledger.v1`)

| Mapping ID | Source (table.field) | CDS element | Target field | Data type (src -> tgt) | Transformation rule | Validation rule | Error handling | Business context |
|---|---|---|---|---|---|---|---|---|
| MAP-ML-001 | MBEW/CKMLHD.KALNR + BDATJ, POPER | custom Z_C_MATLEDGERPERIOD | materialValuation.valuationId | -> string(70) | CONCAT(BWKEY,'-',ALPHA_OUT(MATNR),'-',COALESCE(NULLIF(BWTAR,''),'_'),'-',BDATJ,LPAD(POPER,3,'0')) | NOT NULL; unique | ERR-MAP-001 -> DLQ | One record per material, valuation area, valuation type and period. |
| MAP-ML-002 | MBEW.MATNR | Material | materialValuation.materialId | CHAR40 -> string(40) | ALPHA_OUT(MATNR) (40-char material number in S/4HANA) | exists in material cache | ERR-MAP-021 -> park + on-demand | Material key shared with inventoryPosition and purchaseOrder. |
| MAP-ML-003 | MBEW.BWKEY (+T001K.BUKRS) | ValuationArea, CompanyCode | materialValuation.plant, materialValuation.companyCode, materialValuation.tenantId | CHAR4 -> string | plant = BWKEY (valuation at plant level); companyCode = T001K lookup; tenantId = tenant_map | plant in PL01..PL07 | ERR-MAP-008 | Plant-level cost visibility. |
| MAP-ML-004 | MBEW.VPRSV | InventoryValuationProcedure | materialValuation.priceControl | CHAR1 -> enum | 'S' -> 'STANDARD'; 'V' -> 'MOVING_AVERAGE' | NOT NULL | ERR-MAP-018 -> DLQ | Determines whether price differences arise. |
| MAP-ML-005 | MBEW.STPRS, VERPR, PEINH | StandardPrice, MovingAveragePrice, PriceUnit | materialValuation.standardPricePerUnit, materialValuation.movingAveragePricePerUnit | CURR(11,2), DEC5 -> decimal(19,6) | x / PEINH (PEINH=0 -> ERR-MAP-006); no rounding until serialise (6 dp) | > 0 for valuated stock | ERR-MAP-006 -> DLQ | Standard cost baseline. |
| MAP-ML-006 | CKMLCR.PVPRS, PEINH (CURTP='10') | custom Z_C_MATLEDGERPERIOD.PeriodicUnitPrice | materialValuation.periodicUnitPrice | CURR -> decimal(19,6) | PVPRS / PEINH; only after period-end closing status (CKMLPP.STATUS >= closing) else null | If closed, NOT NULL | ERR-MAP-001 -> warn (period not closed) | Actual costing layer (Day 7): actual unit cost after ML closing. |
| MAP-ML-007 | MLDOC.PRD, KDM (single+multi-level) via ACDOCA ML lines | custom Z_C_MATLEDGERPERIOD | materialValuation.priceDifferenceLC, exchangeRateDifferenceLC, priceDifferenceToInventoryLC, priceDifferenceToConsumptionLC | CURR -> decimal(17,2) | PD = SUM(PRD); toInventory = ROUND_HALF_EVEN(PD * endQty / (endQty + consumedQty),2); toConsumption = PD - toInventory; qty sum 0 -> all to consumption | toInventory + toConsumption = PD exactly | ERR-MAP-006 -> DLQ | Price difference allocation between ending stock and COGS (Day 7). |
| MAP-ML-008 | MBEW.LBKUM, SALK3; MARA.MEINS | custom Z_C_MATLEDGERPERIOD | materialValuation.totalStockQty, materialValuation.totalStockValueLC, materialValuation.baseUnit | QUAN(13,3), CURR -> decimal(16,3), decimal(17,2), string(3) | Direct; baseUnit = T006.ISOCODE of MEINS | S-price: \|SALK3 - LBKUM*STPRS/PEINH\| <= 1.00 INR (DQ-036) | ERR-MAP-022 -> warn | Stock value ties to inventory GL accounts. |
| MAP-ML-009 | CKMLCR.BDATJ, POPER | FiscalYear, FiscalPeriod | materialValuation.fiscalYear, fiscalPeriod, calendarYear, calendarMonth | NUMC -> string, integer | As MAP-GL-015/016 | POPER 1..12 (ML has no special periods) | ERR-MAP-012 -> DLQ | Period alignment with GL. |

## 10. PO - Purchase Orders (SRC-007 -> DST-007, `purchaseOrder`, topic `sap.raw.po.v1`)

| Mapping ID | Source (table.field) | CDS element | Target field | Data type (src -> tgt) | Transformation rule | Validation rule | Error handling | Business context |
|---|---|---|---|---|---|---|---|---|
| MAP-PO-001 | EKKO.EBELN, EKPO.EBELP, EKKO.BUKRS | I_PurchaseOrderItemAPI01.PurchaseOrder, PurchaseOrderItem | purchaseOrder.purchaseOrderId, purchaseOrder.purchaseOrderItemId | CHAR10, NUMC5 -> string | purchaseOrderId = CONCAT(BUKRS,'-',ALPHA_OUT(EBELN)); itemId = CONCAT(purchaseOrderId,'-',EBELP) | NOT NULL; unique | ERR-MAP-001 -> DLQ | Item-level record; header fields repeated. |
| MAP-PO-002 | EKKO.LIFNR | I_PurchaseOrderAPI01.Supplier | purchaseOrder.vendorId | CHAR10 -> string | ALPHA_OUT(LIFNR) | exists in vendor master (DQ-020) | ERR-MAP-021 -> park + on-demand | PO to vendor consistency (A4 target 100%). |
| MAP-PO-003 | EKKO.BSART, BSTYP, EKORG, EKGRP, BEDAT | PurchaseOrderType, PurchasingOrganization, PurchasingGroup, PurchaseOrderDate | purchaseOrder.orderType, purchasingOrg, purchasingGroup, orderDate | CHAR4, CHAR1, DATS -> enum, string, date | orderType = LOOKUP (NB->STANDARD, FO->FRAMEWORK, UB->STOCK_TRANSFER, else OTHER); BSTYP must be 'F'; orderDate = FORMAT(BEDAT) | BSTYP='F' | ERR-MAP-018 -> OTHER + warn | Procurement analytics by purchasing org. |
| MAP-PO-004 | EKPO.MATNR, TXZ01, WERKS, KNTTP | Material, PurchaseOrderItemText, Plant, AccountAssignmentCategory | purchaseOrder.materialId, itemText, plant, accountAssignment | CHAR40, CHAR40 -> string | ALPHA_OUT(MATNR) (blank for service/text items -> null); itemText NFC | plant in PL01..PL07 | ERR-MAP-018 -> warn | Spend by material and plant. |
| MAP-PO-005 | EKPO.MENGE, MEINS | OrderQuantity, PurchaseOrderQuantityUnit | purchaseOrder.orderedQty, purchaseOrder.unit | QUAN(13,3), UNIT -> decimal(16,3), string(3) | unit = T006.ISOCODE(MEINS) | orderedQty > 0; unit mapped (DQ-040) | ERR-MAP-018 -> DLQ | Quantity basis for GR/IR. |
| MAP-PO-006 | EKPO.NETPR, PEINH, NETWR; EKKO.WAERS, WKURS | NetPriceAmount, NetPriceQuantity, NetAmount, DocumentCurrency, ExchangeRate | purchaseOrder.netPricePerUnit, netValueTC, transactionCurrency, netValueLC, fx.rate, fx.rateDate, fx.isStaleRate | CURR, DEC -> decimal | netPricePerUnit = NETPR/PEINH; netValueTC = NETWR; netValueLC = IF WAERS='INR' THEN NETWR ELSE convert(NETWR, WAERS->INR, rate type M, BEDAT) (D3 s.4); fixed rate (EKKO.KUFIX='X') -> use WKURS | PEINH > 0; ISO 4217 | ERR-MAP-005 stale-rate flag; ERR-MAP-006 -> DLQ | Commitment value in INR (SAP does not store PO value in LC). |
| MAP-PO-007 | PRCD_ELEMENTS.KSCHL, KBETR, KWERT, WAERS (EKKO.KNUMV) | I_PurOrdPricingElementAPI01 (to confirm, else custom Z view) | purchaseOrder.pricingConditions[] {conditionType, rate, valueTC, currency} | CHAR4, CURR -> array | Collect active conditions (KINAK blank) per item; conditionType = KSCHL (e.g. PB00 gross, FRA1 freight, GST conditions JICG/JISG/JIIG per L-04) | SUM(net-relevant KWERT) = NETWR within 0.01 | ERR-MAP-022 -> warn | Pricing condition extraction (Day 7): freight and GST visibility per PO. |
| MAP-PO-008 | EKET.EINDT, MENGE, WEMNG | I_PurchaseOrdScheduleLineAPI01 | purchaseOrder.deliveryDate, purchaseOrder.openQty | DATS, QUAN -> date, decimal | deliveryDate = MIN(EINDT) over schedule lines with MENGE>WEMNG (else MAX(EINDT)); openQty = SUM(MENGE-WEMNG) floor 0 | WEMNG <= MENGE*(1+EKPO.UEBTO/100) (DQ-037) | ERR-MAP-022 -> warn | Delivery reliability analytics. |
| MAP-PO-009 | EKBE.VGABE, SHKZG, MENGE, DMBTR | custom Z_C_PURCHASEORDERHISTORY (EKBE) | purchaseOrder.grQty, grValueLC, irQty, irValueLC | QUAN, CURR -> decimal | s = IF SHKZG='S' THEN 1 ELSE -1; gr* = SUM(s*x) WHERE VGABE='1'; ir* = SUM(s*x) WHERE VGABE='2' | grQty >= 0 | ERR-MAP-006 -> DLQ | P2P stage linkage PO -> GR -> invoice (TST-FNC-007). |
| MAP-PO-010 | derived from MAP-PO-009, EKPO.ELIKZ, LOEKZ | - | purchaseOrder.grIrBalanceLC, purchaseOrder.grIrStatus, purchaseOrder.itemStatus | -> decimal, enum, enum | grIrBalanceLC = grValueLC - irValueLC; grIrStatus = 0 -> BALANCED; >0 -> GR_NOT_INVOICED; <0 -> INVOICED_NOT_RECEIVED; itemStatus: LOEKZ='L' -> DELETED; ELIKZ='X' -> DELIVERY_COMPLETED; else OPEN | \|grIrBalanceLC\| older than 90 days flagged | - | GR/IR clearing account analytics (Day 7); month-end accrual check. |

## 11. SO - Sales Orders (SRC-008 -> DST-008, `salesOrder`, topic `sap.raw.so.v1`)

| Mapping ID | Source (table.field) | CDS element | Target field | Data type (src -> tgt) | Transformation rule | Validation rule | Error handling | Business context |
|---|---|---|---|---|---|---|---|---|
| MAP-SO-001 | VBAK.VBELN, VBAP.POSNR, VBAK.BUKRS_VF | I_SalesOrderItem.SalesOrder, SalesOrderItem | salesOrder.salesOrderId, salesOrder.salesOrderItemId | CHAR10, NUMC6 -> string | salesOrderId = CONCAT(BUKRS_VF,'-',ALPHA_OUT(VBELN)); itemId = CONCAT(salesOrderId,'-',POSNR) | NOT NULL; unique | ERR-MAP-001 -> DLQ | Item-level record. |
| MAP-SO-002 | VBAK.KUNNR | I_SalesOrder.SoldToParty | salesOrder.customerId | CHAR10 -> string | ALPHA_OUT(KUNNR) | exists in customer master | ERR-MAP-021 -> park + on-demand | Order book by customer. |
| MAP-SO-003 | VBAK.AUART, VKORG, VTWEG, SPART | SalesOrderType, SalesOrganization, DistributionChannel, OrganizationDivision | salesOrder.orderType, salesOrder.salesArea | CHAR4 -> enum, string | orderType LOOKUP (OR->STANDARD, RE->RETURN, KB->CONSIGNMENT, else OTHER); salesArea = CONCAT(VKORG,'/',VTWEG,'/',SPART) | Mapped value | ERR-MAP-018 -> OTHER + warn | Returns must be distinguished from standard orders. |
| MAP-SO-004 | VBAP.MATNR, ARKTX, KWMENG, VRKME, WERKS | Material, SalesOrderItemText, OrderQuantity, OrderQuantityUnit, Plant | salesOrder.materialId, itemText, orderedQty, unit, plant | CHAR40, QUAN, UNIT -> string, decimal, string(3) | ALPHA_OUT(MATNR); unit = T006.ISOCODE | orderedQty > 0 (except returns); DQ-040 | ERR-MAP-018 -> DLQ | Demand by plant. |
| MAP-SO-005 | VBAP.NETWR, WAERK; VBKD.KURRF, PRSDT | NetAmount, TransactionCurrency | salesOrder.netValueTC, transactionCurrency, netValueLC, fx.rate, fx.rateDate, fx.isStaleRate | CURR -> decimal(17,2) | netValueLC = IF WAERK='INR' THEN NETWR ELSE NETWR * KURRF (if KURRF set) ELSE convert(TCURR M at PRSDT) | ISO 4217 | ERR-MAP-005 stale flag | Order book value in INR. |
| MAP-SO-006 | VBEP.EDATU, BMENG (ETENR) | I_SalesOrderScheduleLine.ConfirmedDeliveryDate, ConfdOrderQtyByMatlAvailCheck | salesOrder.confirmedDeliveryDate, salesOrder.confirmedQty | DATS, QUAN -> date, decimal | MIN(EDATU WHERE BMENG>0); confirmedQty = SUM(BMENG) | confirmedQty <= orderedQty | ERR-MAP-022 -> warn | Delivery promise tracking. |
| MAP-SO-007 | VBAP.GBSTA, LFSTA, FKSTA, ABGRU | SDProcessStatus, DeliveryStatus, OrderRelatedBillingStatus, SalesDocumentRjcnReason | salesOrder.revenueRecognitionStage | CHAR1 x4 -> enum | ABGRU<>'' -> CANCELLED; GBSTA='C' AND FKSTA='C' -> COMPLETED; FKSTA='C' -> BILLED; LFSTA='C' AND FKSTA<>'C' -> DELIVERED_NOT_BILLED; LFSTA='B' -> PARTIALLY_DELIVERED; else BOOKED (Lookups L-07) | Stage never moves backward except to CANCELLED (warn) | ERR-MAP-018 -> warn | Revenue recognition stage (Day 7, Ind AS 115): DELIVERED_NOT_BILLED = unbilled revenue accrual candidate. |
| MAP-SO-008 | VBAK.ERDAT, ERZET | CreationDate, CreationTime | salesOrder.createdAt | DATS+TIMS -> date-time | CONCAT(FORMAT(ERDAT),'T',FORMAT(ERZET,'HH:mm:ss'),'+05:30') (SAP server time zone IST) | NOT NULL; <= now | ERR-MAP-002 -> DLQ | Order intake trend. |
| MAP-SO-009 | VBAP.PRCTR | ProfitCenter | salesOrder.profitCentre | CHAR10 -> string | ALPHA_OUT(PRCTR) | exists in PC master (DQ-019) | ERR-MAP-013 -> park | Order book by profit centre and segment. |

## 12. FA - Fixed Assets (SRC-009 -> DST-009, `fixedAsset`, topic `sap.raw.fixedasset.v1`)

| Mapping ID | Source (table.field) | CDS element | Target field | Data type (src -> tgt) | Transformation rule | Validation rule | Error handling | Business context |
|---|---|---|---|---|---|---|---|---|
| MAP-FA-001 | ANLA.BUKRS, ANLN1, ANLN2 | I_FixedAsset.CompanyCode, MasterFixedAsset, FixedAsset | fixedAsset.assetId | CHAR4, CHAR12, CHAR4 -> string(25) | CONCAT(BUKRS,'-',ALPHA_OUT(ANLN1),'-',ALPHA_OUT(ANLN2)) | NOT NULL; unique | ERR-MAP-001 -> DLQ | Asset register key. |
| MAP-FA-002 | ANLA.ANLKL, TXT50 | AssetClass, FixedAssetDescription | fixedAsset.assetClass, fixedAsset.description | CHAR8, CHAR50 -> string | ALPHA_OUT(ANLKL); TXT50 NFC | assetClass in class list | ERR-MAP-018 -> warn | Plant and machinery vs buildings analytics. |
| MAP-FA-003 | ANLA.AKTIV, DEAKT, ZUGDT | AssetCapitalizationDate, AssetDeactivationDate | fixedAsset.capitalisationDate, deactivationDate, status | DATS -> date, enum | status: DEAKT set -> RETIRED; AKTIV blank -> UNDER_CONSTRUCTION; else ACTIVE | deactivationDate >= capitalisationDate | ERR-MAP-002 -> DLQ | CWIP (assets under construction) separated. |
| MAP-FA-004 | ANLB.AFASL, AFABE | custom Z_C_ASSETVALUATION | fixedAsset.depreciationMethod, fixedAsset.depreciationArea, fixedAsset.depreciationKey | CHAR4, NUMC2 -> enum, string | depreciationKey = AFASL; method = LOOKUP dep_method(AFASL) (Lookups L-06) -> STRAIGHT_LINE, WRITTEN_DOWN_VALUE, UNITS_OF_PRODUCTION, NO_DEPRECIATION; one record per area (01 book, 15 income tax; confirm areas) | Mapped value | ERR-MAP-018 -> warn | Depreciation method mapping (Day 7): Companies Act Sch. II book vs Income Tax WDV. |
| MAP-FA-005 | ANLB.NDJAR, NDPER | custom Z_C_ASSETVALUATION | fixedAsset.usefulLifeMonths | NUMC3, NUMC3 -> integer | NDJAR*12 + NDPER | > 0 when method <> NO_DEPRECIATION | ERR-MAP-001 -> warn | Remaining-life analytics. |
| MAP-FA-006 | ANLC.KANSW+ANSWL, KNAFA+NAFAG (compat. view FAAV_ANLC) | custom Z_C_ASSETVALUATION | fixedAsset.acquisitionValueLC, accumulatedDepreciationLC, netBookValueLC | CURR -> decimal(17,2) | APC = KANSW+ANSWL; accDep = -(KNAFA+NAFAG) shown positive; NBV = APC - accDep | NBV >= 0; accDep <= APC (DQ-038) | ERR-MAP-022 -> business exception | Net block on balance sheet. |
| MAP-FA-007 | ANLP.NAFAZ, PERAF, GJAHR | custom Z_C_ASSETVALUATION | fixedAsset.periodDepreciationLC, fiscalYear, fiscalPeriod | CURR, NUMC3 -> decimal, string, integer | ABS(NAFAZ) per posted period PERAF; fiscalYear per MAP-GL-015 | PERAF 1..12 | ERR-MAP-012 -> DLQ | Monthly depreciation charge trend. |
| MAP-FA-008 | ANLZ.KOSTL, PRCTR, WERKS (BDATU, ADATU) | I_FixedAssetAssgmt | fixedAsset.costCentre, profitCentre, plant | CHAR10, CHAR4 -> string | Select interval with ADATU <= asOfDate <= BDATU; ALPHA_OUT | costCentre exists (DQ-018) | ERR-MAP-003 -> park | Time-dependent assignment; depreciation by plant. |

## 13. BNK - Bank Statements (SRC-010 -> DST-010, `bankTransaction`, topic `sap.raw.bank.v1`)

| Mapping ID | Source (table.field) | CDS element | Target field | Data type (src -> tgt) | Transformation rule | Validation rule | Error handling | Business context |
|---|---|---|---|---|---|---|---|---|
| MAP-BNK-001 | FEBKO.BUKRS, FEBEP.KUKEY, ESNUM | custom Z_C_BANKSTATEMENTITEM.CompanyCode, BankStatementShortID, BankStatementItem | bankTransaction.bankTransactionId | CHAR4, NUMC8, NUMC5 -> string(30) | CONCAT(BUKRS,'-',LTRIM(KUKEY,'0'),'-',ESNUM) | NOT NULL; unique | ERR-MAP-001 -> DLQ | Statement line key. |
| MAP-BNK-002 | FEBKO.HBKID, HKTID, AZNUM, AZDAT, WAERS | HouseBank, HouseBankAccount, StatementNumber, StatementDate, AccountCurrency | bankTransaction.houseBankId, bankAccountId, statementNumber, statementDate, accountCurrency | CHAR5, CHAR5, NUMC5, DATS, CUKY -> string, date | bankAccountId = CONCAT(HBKID,'-',HKTID) (no full account number sent) | ISO 4217 | ERR-MAP-004 | Account-level cash position; account numbers not exposed. |
| MAP-BNK-003 | FEBKO.EFART (statement import format) | StatementFormat | bankTransaction.sourceFormat | CHAR1 -> enum | LOOKUP bank_format (Lookups L-11) -> MT940, BAI2, CAMT053, MULTICASH, OTHER; selects normalisation profile for MAP-BNK-005 | Mapped value | ERR-MAP-018 -> OTHER + warn | Statement format normalisation (Day 7). |
| MAP-BNK-004 | FEBEP.KWBTR, EPVOZ | AmountInAccountCurrency, DebitCreditCode | bankTransaction.amount, bankTransaction.direction | CURR -> decimal(17,2), enum | amount = KWBTR * (IF EPVOZ='S' THEN -1 ELSE 1); direction = 'INFLOW' if amount>0 else 'OUTFLOW'. Source-format sign already resolved by SAP (MT940 :61: C/D/RC/RD; BAI2 type 100-399 credit, 400-699 debit; CAMT.053 CdtDbtInd CRDT/DBIT) | amount <> 0 | ERR-MAP-001 -> DLQ | Common signed amount across formats. |
| MAP-BNK-005 | FEBEP.VGEXT (+VGINT) | ExternalTransactionType, PostingRule | bankTransaction.transactionType, bankTransaction.externalCode | CHAR27 -> enum, string | transactionType = LOOKUP bank_txn_map(sourceFormat, VGEXT) -> INCOMING_TRANSFER, OUTGOING_TRANSFER, CHEQUE, CASH, FEE, INTEREST, TAX, OTHER (e.g. MT940 NTRF, BAI2 195, CAMT PMNT/RCDT/ESCT -> INCOMING_TRANSFER) | Mapped value | ERR-MAP-018 -> OTHER + warn | Cash-flow categorisation regardless of bank format. |
| MAP-BNK-006 | FEBEP.VALUT, BUDAT | ValueDate, PostingDate | bankTransaction.valueDate, bankTransaction.bookingDate | DATS -> date | FORMAT() | NOT NULL; \|valueDate - bookingDate\| <= 5 days else warn | ERR-MAP-002 -> DLQ | Value-dated cash position. |
| MAP-BNK-007 | FEBEP.VB1OK, VB2OK, BELNR, NBBLN | PostingArea1Done, PostingArea2Done | bankTransaction.clearingStatus, bankTransaction.glDocumentId | CHAR1 -> enum | VB1OK='X' AND VB2OK='X' -> CLEARED; VB1OK='X' -> POSTED_NOT_CLEARED; else OPEN; glDocumentId from BELNR | - | - | TST-FNC-008: matched items CLEARED, unmatched OPEN. |
| MAP-BNK-008 | FEBEP.PARTN, ZUONR, CHECT, SGTXT | PartnerName, Assignment, ChequeNumber, ItemText | bankTransaction.counterpartyName, reference, chequeNumber, narrative | CHAR -> string UTF-8 | NFC(TRIM); narrative max 140 chars (code points) | DQ-039 | warn | Supports manual matching review. |
| MAP-BNK-009 | FEBKO.SSBTR, SSVOZ, ESBTR, ESVOZ, SUMSO, SUMHA | OpeningBalance, ClosingBalance, TotalDebit, TotalCredit | bankTransaction.statement.openingBalance, closingBalance | CURR -> decimal(17,2) | signed by SSVOZ/ESVOZ ('S' negative) | opening + SUM(item amount) = closing (DQ-031) | ERR-MAP-022 -> hold statement, business exception (treasury) | Statement completeness control. |

## 14. BUD - Budget vs Actual (SRC-011 -> DST-011, `budgetActual`, topic `sap.raw.budget.v1`)

| Mapping ID | Source (table.field) | CDS element | Target field | Data type (src -> tgt) | Transformation rule | Validation rule | Error handling | Business context |
|---|---|---|---|---|---|---|---|---|
| MAP-BUD-001 | COSP/COSS.OBJNR, KSTAR, GJAHR, VERSN | custom Z_C_COBUDGETACTUAL | budgetActual.budgetActualId, budgetActual.costCentre, budgetActual.costElement | CHAR22, CHAR10 -> string | OBJNR 'KS'+KOKRS+KOSTL -> costCentre = ALPHA_OUT(SUBSTR(OBJNR,7,10)); costElement = ALPHA_OUT(KSTAR); id = CONCAT('MCCA-',costCentre,'-',costElement,'-',GJAHR,'-',LPAD(period,3,'0'),'-',VERSN) | OBJNR starts 'KS'; CC exists (DQ-018) | ERR-MAP-003 -> business exception | Budget vs actual per cost centre and cost element. |
| MAP-BUD-002 | COSP/COSS.WKG001 .. WKG016 | custom Z_C_COBUDGETACTUAL | budgetActual.fiscalPeriod, calendarYear, calendarMonth, isSpecialPeriod | CURR x16 -> one row per period | UNPIVOT WKGnnn -> (period=nnn, amount); periods 13-16 per MAP-GL-011; skip rows where plan and actual both 0 | period 1..16 | ERR-MAP-012 | Columns-to-rows normalisation. |
| MAP-BUD-003 | WRTTP (01 plan, 04 actual), VERSN | custom Z_C_COBUDGETACTUAL | budgetActual.planAmountLC, budgetActual.actualAmountLC, budgetActual.planVersion | CURR -> decimal(17,2) | SUM(COSP+COSS) per key: plan = WRTTP '01' AND VERSN='000'; actual = WRTTP '04' VERSN '000' | planVersion='000' | - | Plan version 000 is the approved budget. |
| MAP-BUD-004 | derived | - | budgetActual.varianceLC, budgetActual.variancePct | -> decimal(17,2), decimal(9,2) | variance = actual - plan; pct = IF plan=0 THEN null ELSE ROUND_HALF_EVEN(variance*100/plan,2) | Must reproduce S_ALR_87013611 (TST-FNC-009) | division guard | Variance analytics for CFO. |

## 15. INV - Inventory (SRC-012 -> DST-012, `inventoryPosition`, topic `sap.raw.inventory.v1`)

| Mapping ID | Source (table.field) | CDS element | Target field | Data type (src -> tgt) | Transformation rule | Validation rule | Error handling | Business context |
|---|---|---|---|---|---|---|---|---|
| MAP-INV-001 | MARD.MATNR, WERKS, LGORT | I_MaterialStock.Material, Plant, StorageLocation | inventoryPosition.inventoryPositionId, materialId, plant, storageLocation, snapshotDate | CHAR40, CHAR4, CHAR4 -> string, date | id = CONCAT(WERKS,'-',LGORT,'-',ALPHA_OUT(MATNR),'-',snapshotDate); snapshotDate = extraction date (IST) | NOT NULL; unique per snapshot | ERR-MAP-001 -> DLQ | Daily stock snapshot plus intraday deltas. |
| MAP-INV-002 | MARD.LABST, INSME, SPEME, RETME, UMLME | I_MaterialStock by InventoryStockType | inventoryPosition.unrestrictedQty, qualityInspectionQty, blockedQty, returnsQty, inTransferQty | QUAN(13,3) -> decimal(16,3) | Direct per stock category | >= 0 | ERR-MAP-001 -> 0 + warn | Usable vs blocked stock for operations. |
| MAP-INV-003 | MBEW.SALK3, LBKUM (BWKEY=WERKS) | - | inventoryPosition.unitValueLC, inventoryPosition.stockValueLC | CURR -> decimal | unitValue = SALK3/LBKUM (LBKUM=0 -> STPRS/PEINH or VERPR/PEINH); stockValue = ROUND_HALF_EVEN(totalQty*unitValue,2); plant total reconciled to SALK3 | SUM(stockValueLC per plant/material) = SALK3 within 1.00 | ERR-MAP-006 -> DLQ | Storage-location valuation (SAP values at plant level). |
| MAP-INV-004 | MARA.MEINS, MTART | Material.MaterialBaseUnit, MaterialType | inventoryPosition.baseUnit, materialType | UNIT, CHAR4 -> string(3), enum | unit = T006.ISOCODE; MTART ROH->RAW, HALB->SEMI_FINISHED, FERT->FINISHED, HIBE->OPERATING_SUPPLIES, else OTHER | DQ-040 | ERR-MAP-018 -> OTHER | Stock mix analytics. |

## 16. Lookups

### L-01 Fiscal period (V3) -> calendar

| SAP period (POPER) | fiscalPeriod | calendarMonth | calendarYear | isSpecialPeriod | adjustmentPeriod |
|---|---|---|---|---|---|
| 001 | 1 | 4 (Apr) | GJAHR | false | null |
| 002 | 2 | 5 (May) | GJAHR | false | null |
| 003 | 3 | 6 (Jun) | GJAHR | false | null |
| 004 | 4 | 7 (Jul) | GJAHR | false | null |
| 005 | 5 | 8 (Aug) | GJAHR | false | null |
| 006 | 6 | 9 (Sep) | GJAHR | false | null |
| 007 | 7 | 10 (Oct) | GJAHR | false | null |
| 008 | 8 | 11 (Nov) | GJAHR | false | null |
| 009 | 9 | 12 (Dec) | GJAHR | false | null |
| 010 | 10 | 1 (Jan) | GJAHR+1 | false | null |
| 011 | 11 | 2 (Feb) | GJAHR+1 | false | null |
| 012 | 12 | 3 (Mar) | GJAHR+1 | false | null |
| 013-016 | 12 | 3 (Mar) | GJAHR+1 | true | 13..16 |

### L-02 Ageing buckets (days past net due date)

| Enum | Label | Rule (d = asOfDate - netDueDate) |
|---|---|---|
| NOT_DUE | Not due | d < 0 |
| D0_30 | 0-30 | 0 <= d <= 30 |
| D31_60 | 31-60 | 31 <= d <= 60 |
| D61_90 | 61-90 | 61 <= d <= 90 |
| D91_180 | 91-180 | 91 <= d <= 180 |
| D180_PLUS | >180 | d > 180 |

### L-03 Document type (BLART) -> documentType

| BLART | documentType | Note |
|---|---|---|
| SA | GENERAL_JOURNAL |  |
| AB | CLEARING |  |
| KR | VENDOR_INVOICE |  |
| KG | VENDOR_CREDIT_MEMO |  |
| KZ | VENDOR_PAYMENT |  |
| RE | INVOICE_RECEIPT | MIRO logistics invoice |
| WE | GOODS_RECEIPT |  |
| WA | GOODS_ISSUE |  |
| WL | GOODS_ISSUE_DELIVERY |  |
| DR | CUSTOMER_INVOICE |  |
| DG | CUSTOMER_CREDIT_MEMO |  |
| DZ | CUSTOMER_PAYMENT |  |
| RV | BILLING_TRANSFER | SD billing |
| AA | ASSET_POSTING |  |
| AF | DEPRECIATION |  |
| ZR | BANK_STATEMENT | client-configured; confirm |
| (other) | OTHER | ERR-MAP-018 warn |

### L-04 GST component determination

| Component | Condition type (KSCHL, India GST default) | Tax key (KTOSL, default) | Target field |
|---|---|---|---|
| CGST | JICG | JIC | gst.cgst |
| SGST | JISG | JIS | gst.sgst |
| IGST | JIIG | JII | gst.igst |
| UTGST | JIUG | JIU | gst.utgst |
| Cess | client-specific (confirm in tax workshop) | client-specific | gst.cess |
| Non-deductible | - | NVV | gst.isItcEligible=false |

### L-05 Cost centre category (KOSAR)

| KOSAR (client config TKA05, confirm) | category |
|---|---|
| F | PRODUCTION |
| H | SERVICE |
| V | ADMINISTRATION |
| W | SALES |
| E | R_AND_D |
| (other) | OTHER |

### L-06 Depreciation key (AFASL) -> method

| AFASL (client config, confirm) | depreciationMethod |
|---|---|
| LINA / LINS / LINK | STRAIGHT_LINE |
| DG10 / DG20 / client WDV keys | WRITTEN_DOWN_VALUE |
| STCK / units keys | UNITS_OF_PRODUCTION |
| 0000 | NO_DEPRECIATION |

### L-07 Revenue recognition stage

| Condition (evaluated in order) | revenueRecognitionStage |
|---|---|
| ABGRU not blank | CANCELLED |
| GBSTA='C' and FKSTA='C' | COMPLETED |
| FKSTA='C' | BILLED |
| LFSTA='C' and FKSTA<>'C' | DELIVERED_NOT_BILLED |
| LFSTA='B' | PARTIALLY_DELIVERED |
| otherwise | BOOKED |

### L-08 Region -> GST state code (subset)

| Plant/state | LFA1.REGIO (SAP IN) | GST state code |
|---|---|---|
| Maharashtra (PL01-PL03) | 13 | 27 |
| Gujarat (PL04-PL05) | 12 | 24 |
| Tamil Nadu (PL06-PL07) | 22 | 33 |
| Karnataka | 10 | 29 |
| Delhi | 07 | 07 |
| (full table: 38 codes, maintained in integration_control.gst_state) |  |  |

### L-09 Segments

| SEGMENT | Description |
|---|---|
| SEG_AUTO | Automotive components (illustrative, confirm) |
| SEG_IND | Industrial machinery (illustrative, confirm) |
| UNASSIGNED | Default for missing segment |

### L-10 Tenant and plant map

| Company code | tenantId (PRD) | Plants |
|---|---|---|
| MC01 | TNT-MER-MC01 | PL01 Pune, PL02 Nashik, PL03 Aurangabad |
| MC02 | TNT-MER-MC02 | PL04 Ahmedabad, PL05 Rajkot |
| MC03 | TNT-MER-MC03 | PL06 Chennai, PL07 Coimbatore |

### L-11 Bank statement format (FEBKO.EFART) and type codes

| Format | EFART (confirm) | Debit/credit source | Txn code source | Example -> transactionType |
|---|---|---|---|---|
| MT940 | S | ':61:' mark C/D/RC/RD | ':61:' type e.g. NTRF, NCHK, NCHG | NTRF credit -> INCOMING_TRANSFER; NCHK -> CHEQUE; NCHG -> FEE |
| BAI2 | client value | type code 100-399 credit, 400-699 debit | type code | 195 -> INCOMING_TRANSFER; 475 -> CHEQUE; 699 -> OTHER |
| CAMT.053 | client value | Ntry/CdtDbtInd CRDT/DBIT | BkTxCd Domn/Fmly/SubFmly | PMNT/RCDT/ESCT -> INCOMING_TRANSFER; PMNT/ICDT/ESCT -> OUTGOING_TRANSFER |
| Multicash | M | sign of amount | business transaction code | per bank_txn_map |

### L-12 Error codes used in mappings

| Code | Meaning | Action |
|---|---|---|
| ERR-MAP-001 | Required field NULL | Default if defined, else DLQ |
| ERR-MAP-002 | Invalid date | Attempt fix, else DLQ |
| ERR-MAP-003 | Cost centre not found | Park + on-demand sync, then business exception queue |
| ERR-MAP-004 | Currency not ISO 4217 | Typo table, else DLQ |
| ERR-MAP-005 | Exchange rate not found | Nearest rate + stale flag (fx.isStaleRate) |
| ERR-MAP-006 | Rule execution error (division by zero) | DLQ, alert engineering |
| ERR-MAP-007 | Avro schema incompatible (D4) | Halt domain |
| ERR-MAP-008 | Tenant mapping missing (D4) | Hold company code in DLQ (CLS-PRM-03) |
| ERR-MAP-009 | GL account not in CoA mapping (D4) | Business exception queue (GL owner), park |
| ERR-MAP-010 | Journal entry not balanced (D4) | Whole document to business exception queue |
| ERR-MAP-011 | Numeric overflow/precision (D4) | DLQ |
| ERR-MAP-012 | Fiscal period invalid or outside fiscal year (D4) | DLQ |
| ERR-MAP-013 | Profit centre not found (D4) | Park + on-demand sync, then business exception |
| ERR-MAP-014 | Poison message (D4) | DLQ, consumer protection |
| ERR-MAP-015 | GST components inconsistent (D4) | Business exception queue; never net GST |
| ERR-MAP-016* | Tax identifier invalid (GSTIN/PAN) | Quarantine vendor, notify AP, continue (D3 s.12) |
| ERR-MAP-017* | Hierarchy integrity (cycle/orphan/depth) | Cycle: keep previous version; orphan: UNASSIGNED + warn |
| ERR-MAP-018* | Lookup value not mapped (enum) | OTHER + warn ticket |
| ERR-MAP-019* | Duplicate business key in batch | Keep highest changeSeq, log |
| ERR-MAP-020* | Posting date in future (Appendix D label ERR-VAL-007) | Business exception queue |
| ERR-MAP-021* | Referenced partner/material/original document not found | Park + on-demand sync, then business exception |
| ERR-MAP-022* | Control total mismatch (bank statement, pricing, ML/FA values) | Business exception queue |
| * added by D3 | Introduced by this mapping; now in the D4 registry (section 3.2, master list) |  |