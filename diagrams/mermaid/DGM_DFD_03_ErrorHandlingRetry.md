# DGM_DFD_03_ErrorHandlingRetry - Data flow 3: error handling, retry and dead letter

Every failure is classified into one of the 10 classes (CLS-*) and follows one path: retry with jittered backoff, open the circuit, route to the business exception queue, or park in the DLQ.
Full rules, timeouts and the Appendix B code mapping are in D4 (Error Handling Framework).

```mermaid
flowchart TB
  E["Failure at any stage<br/>agent, transform or loader"] --> C{"Error Classifier"}
  C -->|"TRANSIENT<br/>CLS-TRN-01..04"| RB["Retry budget left?"]
  C -->|"PERMANENT<br/>CLS-PRM-01..03"| P["Stop domain or tenant<br/>P1/P2 alert"]
  C -->|"DATA_QUALITY<br/>CLS-DQ-01..02"| BQ["Business exception queue<br/>owner: GL/AP/AR team"]
  C -->|"SYSTEM<br/>CLS-SYS-01"| SYS["Pod restart / failover<br/>offset not committed"]
  RB -->|"yes"| W["wait = min(300, rand(2, 2 x 2^attempt))<br/>429: Retry-After, 503: 60 s linear,<br/>504: once after 30 s"]
  W --> CB{"Circuit breaker state"}
  CB -->|"closed / half-open probe"| RT["Retry call"]
  CB -->|"open: 60 s, doubling to 15 min"| H["Hold, Kafka retains data"]
  H --> CB
  RT -->|"success"| OK["Commit offset, write lineage"]
  RT -->|"failure"| C
  RB -->|"no, attempts exhausted"| D["dlq.domain.v1<br/>+ DLQ index + S3 payload"]
  P --> D
  BQ -->|"master data fixed in SAP"| RP["Replay from Ops UI"]
  D --> UI["Ops UI: inspect, fix, replay"]
  UI --> RP
  RP -->|"same Idempotency-Key"| RT
  SYS --> RT
```
