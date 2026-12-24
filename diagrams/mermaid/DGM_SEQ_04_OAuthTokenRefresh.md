# DGM_SEQ_04_OAuthTokenRefresh - Sequence 4: OAuth 2.0 token lifecycle

The Token Manager fetches a token with client credentials, refreshes it at 80% of the 3,600 s TTL (2,880 s) and handles a 401 mid-flight with one single-flight refresh. INVALID_TOKEN or INSUFFICIENT_SCOPE are not retried (CLS-PRM-01).
Client secret lives in AWS Secrets Manager and rotates every 90 days with an overlap period.

```mermaid
sequenceDiagram
  autonumber
  participant LD as Loader worker
  participant TM as Token Manager
  participant SM as AWS Secrets Manager
  participant AS as FinSight auth /oauth2/token
  participant FS as FinSight API

  TM->>SM: GetSecretValue finsight/mer/client
  SM-->>TM: client_id, client_secret
  TM->>AS: POST grant_type=client_credentials, scopes gl.write ... batches.read
  AS-->>TM: access_token TTL 3600, refresh_token TTL 24 h
  LD->>TM: get token
  TM-->>LD: cached access_token
  LD->>FS: POST journal-entries:batch Bearer token
  FS-->>LD: 202
  Note over TM: t = 2,880 s, 80% of TTL
  TM->>AS: POST grant_type=refresh_token
  alt refresh ok
    AS-->>TM: new access_token
  else refresh rejected or refresh_token older than 24 h
    TM->>AS: POST grant_type=client_credentials
    AS-->>TM: new access_token + refresh_token
  end
  LD->>FS: POST payables:batch
  FS-->>LD: 401 TOKEN_EXPIRED, clock skew
  LD->>TM: invalidate and refresh, single-flight
  TM->>AS: POST grant_type=refresh_token
  AS-->>TM: new access_token
  LD->>FS: retry once
  FS-->>LD: 202
  alt 401 INVALID_TOKEN or 403 INSUFFICIENT_SCOPE
    LD->>LD: CLS-PRM-01, open tenant circuit, no auto-retry, P1 alert to security
  end
```
