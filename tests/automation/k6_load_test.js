// k6 load test sketch for DST-001 (POST /journal-entries:batch).
// Traces: TST-NFR-001 (500K GL entries), TST-NFR-003 (500 concurrent requests, P95 < 5 s),
//         TST-NFR-006 (5x festival spike). See docs/D7_Integration_Testing_Plan_v1.md.
//
// Target: FinSight sandbox tenant (TNT-MER-MC01-SBX) or the Prism mock built from D2 OpenAPI.
// Run (PERF environment only, never PRD):
//   k6 run -e BASE_URL=https://api.finsight.zetheta.com/api/v2 -e TENANT=TNT-MER-MC01-SBX \
//          -e TOKEN=$FINSIGHT_SBX_TOKEN -e SCENARIO=peak tests/automation/k6_load_test.js
//
// Sizing: 500 batches x 1,000 records = 500,000 GL lines. Tenant limit 600 req/min, burst 50,
// so a single tenant can absorb ~10 batch calls/s = 10,000 records/s at most.
import http from 'k6/http';
import { check } from 'k6';
import crypto from 'k6/crypto';
import { Counter, Rate, Trend } from 'k6/metrics';
import { uuidv4 } from 'https://jslib.k6.io/k6-utils/1.4.0/index.js';

const BASE_URL = __ENV.BASE_URL || 'https://api.finsight.zetheta.com/api/v2';
const TENANT = __ENV.TENANT || 'TNT-MER-MC01-SBX';
const TOKEN = __ENV.TOKEN || 'replace-me';
const RECORDS_PER_BATCH = Number(__ENV.RECORDS_PER_BATCH || 1000);
const SCENARIO = __ENV.SCENARIO || 'peak';

const recordsAccepted = new Counter('records_accepted');
const throttled = new Rate('http_429_rate');
const batchLatency = new Trend('batch_latency_ms', true);

const scenarios = {
  // TST-NFR-001: 500 batch calls of 1,000 lines, paced under the 600 req/min tenant limit.
  peak: { executor: 'shared-iterations', vus: 20, iterations: 500, maxDuration: '2h' },
  // TST-NFR-003: 500 concurrent requests (expect controlled 429 beyond burst 50).
  concurrency: { executor: 'per-vu-iterations', vus: 500, iterations: 1, maxDuration: '10m' },
  // TST-NFR-006: festival spike, 70K/day baseline rate stepping to 5x then 10x.
  spike: {
    executor: 'ramping-arrival-rate', startRate: 1, timeUnit: '1s', preAllocatedVUs: 50, maxVUs: 200,
    stages: [
      { target: 1, duration: '5m' },   // ~ baseline
      { target: 5, duration: '2m' },   // 5x step
      { target: 5, duration: '20m' },
      { target: 10, duration: '2m' },  // 10x design ceiling (~ rate-limit edge)
      { target: 10, duration: '10m' },
      { target: 1, duration: '5m' },
    ],
  },
};

export const options = {
  scenarios: { [SCENARIO]: scenarios[SCENARIO] },
  thresholds: {
    http_req_failed: ['rate<0.01'],                       // <1% non-2xx excluding expected 429
    'http_req_duration{expected_response:true}': ['p(95)<5000'],
    http_429_rate: SCENARIO === 'concurrency' ? ['rate<0.95'] : ['rate<0.05'],
  },
};

function pad(n, w) { return String(n).padStart(w, '0'); }

// Record shape follows api/API_FinSight_Destination.yaml (DST-001 JournalEntryBatchRequest).
function buildBatch(iter) {
  const records = [];
  for (let i = 0; i < RECORDS_PER_BATCH; i += 2) {
    const belnr = 100000000 + iter * RECORDS_PER_BATCH + i;
    const docKey = `MC01-2025-${belnr}`;                       // MAP-GL-001
    const amount = (1000 + (i % 97) * 13.37).toFixed(2);
    for (const [line, side, sign, gl] of [[1, 'DEBIT', '', '400100'], [2, 'CREDIT', '-', '211000']]) {
      const lineId = `${docKey}-${pad(line, 3)}`;               // MAP-GL-013
      records.push({
        idempotencyKey: crypto.sha256(`S4H|gl|${lineId}|1`, 'hex'),
        changeType: 'UPSERT',
        journalEntry: {
          documentId: docKey, lineId, lineItem: pad(line, 3), companyCode: 'MC01', ledger: '0L',
          fiscalYear: 'FY2025-26', fiscalPeriod: 1, isSpecialPeriod: false, adjustmentPeriod: null,
          calendarYear: 2025, calendarMonth: 4, postingDate: '2025-04-15', documentDate: '2025-04-15',
          documentType: 'GL_POSTING', glAccount: gl, debitCreditIndicator: side,
          amountLC: `${sign}${amount}`, localCurrency: 'INR',
          amountTC: `${sign}${amount}`, transactionCurrency: 'INR',
          amountGC: `${sign}${amount}`, groupCurrency: 'INR',
        },
        lineage: {
          sapDocumentNumber: pad(belnr, 10), companyCode: 'MC01', fiscalYear: '2025', lineItem: pad(line, 3),
          extractionBatchId: 'k6-load-test', transformVersion: 'k6', sourceEndpoint: 'SRC-001', sourceObject: 'ACDOCA',
        },
      });
    }
  }
  return records;
}

export default function () {
  const iter = __ITER + __VU * 100000;
  const now = new Date();
  const stamp = now.toISOString().replace(/[-:T]/g, '').slice(0, 12);
  const batchId = `BATCH-GL-${stamp}-${pad(iter % 1000, 3)}`;
  const records = buildBatch(iter);
  const body = JSON.stringify({
    batchId, sourceSystem: 'S4H-MER-PRD', domain: 'gl', extractedAt: now.toISOString(),
    recordCount: records.length, records,
  });

  const res = http.post(`${BASE_URL}/tenants/${TENANT}/journal-entries:batch`, body, {
    headers: {
      'Content-Type': 'application/json',
      Authorization: `Bearer ${TOKEN}`,
      'Idempotency-Key': crypto.sha256(`S4H|gl|${batchId}|${uuidv4()}`, 'hex'), // unique per call in load test
      'X-Correlation-ID': uuidv4(),
      'X-Batch-ID': batchId,
      'X-Source-System': 'S4H-MER-PRD',
      'Content-Encoding': 'identity',
    },
    timeout: '30s',
    tags: { endpoint: 'DST-001' },
  });

  throttled.add(res.status === 429);
  batchLatency.add(res.timings.duration);
  const ok = check(res, {
    'accepted (200/202)': (r) => r.status === 200 || r.status === 202,
    'rate-limit headers present': (r) => r.headers['X-Ratelimit-Remaining'] !== undefined || r.status >= 500,
  });
  if (ok) recordsAccepted.add(RECORDS_PER_BATCH);
}
