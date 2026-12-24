| Field | Value |
|---|---|
| Document ID | D9a |
| Title | Executive Summary for the CFO - Near-Real-Time Financial Analytics |
| Version | v1.0 |
| Date | Project Day 13 |
| Author | `Vinet Kakadea` (Forward Deployed Engineer, Zetheta) |
| Audience | Ananya Krishnan, CFO, Meridian Manufacturing Ltd. |
| Status | For decision |

## The problem and our proposal

Today your management figures come from overnight jobs, so cash, payables, receivables and the general ledger in your reports are about a day old. We will connect SAP to Zetheta FinSight with an automatic feed that sends new postings every 30 minutes, checks every rupee against SAP, and never slows SAP down for your staff. All data stays in India.

## What you get

| Measure | Today | After go-live | Improvement |
|---|---|---|---|
| Cash, payables, receivables, general ledger (Tier 1) | ~24 hours old | **Within 45 minutes** of posting (95% of the time) | 97% fresher |
| Inventory, purchase and sales orders, material costs (Tier 2) | ~24 hours old | Within 60 minutes | 96% fresher |
| Budget vs actual, cost centres, assets (Tier 3) | ~24 hours old | Ready every day by 07:00 | Same-morning view |
| Proof that FinSight matches SAP | Manual spot checks | Automatic check of every batch; daily report by 09:00 to Internal Audit | Zero unexplained differences targeted |
| Finance team effort | ~140 hours/month on downloads and manual reconciliation (assumption below) | ~30 hours/month on exceptions only | **~110 hours/month saved** (~1,350 hours/year) |

Assumption to confirm with your controllers: 8 finance staff spend about 12 hours each at month-end (~96 hours) building reports from SAP downloads and reconciling them, plus about 1.7 hours a day of routine refresh (~44 hours over 26 working days). The feed removes about 75% of the month-end work (72 hours) and 90% of the daily work (40 hours). At a loaded cost of INR 1,500 per hour this is about **INR 20 lakh a year**, and it frees more than a working day per person each month-end.

The larger benefit is working capital. With receivables visible within the hour, collections can act the same day. Each day of debtor days (DSO) is worth about **INR 6.6 crore of cash** at your revenue of INR 2,400 crore. If faster visibility cuts DSO by 2 days, the released cash saves about **INR 1.2 crore a year** at a 9% cost of funds. Your treasury team should validate this estimate.

## How it works

```mermaid
flowchart LR
    A["SAP<br/>(your ERP, Pune)"] -->|"new postings every 30 min"| B["Secure connector<br/>(stays in India)"]
    B -->|"checked and translated"| C["FinSight<br/>analytics"]
    C -->|"live figures"| D["Your dashboards"]
    B -->|"every rupee matched"| E["Daily proof report<br/>for Internal Audit"]
```

## Timeline (indicative, assuming build starts 7 July 2025)

```mermaid
gantt
    dateFormat YYYY-MM-DD
    title Key milestones
    section Prepare
    Design complete              :done, 2025-06-16, 15d
    Build and SAP changes        :2025-07-07, 8w
    Testing and audit checks     :2025-09-01, 9w
    section Go-live
    Wave 1 - MC01 GL, AP, AR     :milestone, 2025-11-16, 0d
    Wave 2 - MC02, MC03 and bank :milestone, 2025-12-21, 0d
    Wave 3 - operations, budget  :milestone, 2026-01-18, 0d
    Support period (hypercare)   :2025-11-16, 2026-02-01
```

Go-live dates avoid Diwali, month-end close, and SAP and FinSight maintenance weekends. We go live in three steps, so each step can be undone in under 15 minutes without affecting SAP.

## Top 3 risks and how we handle them

| Risk (business terms) | What we do about it |
|---|---|
| **SAP becomes slower for your staff.** | The feed has hard usage limits (it uses at most 40 of the 50 connections reserved for it). It stays off during the nightly 01:00-04:30 processing. SAP Basis can stop it instantly. We measure SAP response times every day during the support period. |
| **Figures in FinSight do not match SAP**, for example because 15% of vendor records have faulty GST numbers. | Every batch is checked automatically. Faulty records are set aside and sent to the right finance owner, and the rest keeps flowing. Internal Audit receives a daily proof report. Go-live needs Internal Audit sign-off. |
| **Go-live slips** because SAP changes or the network link to AWS are late. | The network link and SAP work are ordered first, and a backup connection is ready. Phased waves let MC01 go live even if MC02/MC03 need more time. |

## Investment

| Item | Amount |
|---|---|
| Running cost (cloud, monitoring, paging; production plus test environments) | ~INR 6.4-7.0 lakh per month (~INR 76-84 lakh per year); the lower figure assumes 1-year cloud commitments |
| Implementation | Zetheta services per statement of work (not included above) |
| Meridian effort | SAP Basis ~2 days/week during build; 3 finance validators ~4 hours/week during testing; network team for the link set-up |
| Expected return | ~INR 1.4 crore a year (INR 1.2 crore working capital + INR 20 lakh staff time) against ~INR 0.8 crore running cost. The case depends mainly on the DSO assumption. |

## What we need from you

1. **Approve the freshness promise**: 45 minutes for cash, payables, receivables and GL; 60 minutes for operations data; budget and master data by 07:00. Note that this is near-real-time, not second-by-second.
2. **Approve the running budget** of about INR 80 lakh a year.
3. **Nominate three finance validators** (GL, AP, AR leads) for testing and go-live weekends.
4. **Confirm the Wave 1 date** (Sunday 16 November 2025) and the month-end freeze rule (no changes from 3 working days before to 3 working days after month-end).
5. **Ask controllers to clean vendor GST numbers**: about 150 vendor records need correction in SAP.
