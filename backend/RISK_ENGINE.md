# Adaptive login risk policy

The backend computes risk during login and applies the decision before it creates a pre-authentication session. A normal access token is issued only after liveness and registered-face verification have succeeded. Risk decisions are enforced by the login API and every protected API dependency.

## Score

The explainable score is capped at 100 and uses events from the prior 15 minutes unless otherwise specified:

| Signal | Points |
| --- | ---: |
| Each failed credential or pre-auth face/liveness attempt, up to five | 12 |
| Current client IP differs from the latest successful login IP | 25 |
| IP has more than seven recent login events | 5 per event above seven, capped at 25 |
| Explicitly trusted location differs from the last successful trusted location | 25 |

The levels are LOW (0–24), MEDIUM (25–59), HIGH (60–79), and CRITICAL (80–100).

| Level | Backend decision |
| --- | --- |
| LOW | Begin normal face verification; one registered-face match is required. |
| MEDIUM | Create only a pre-authentication session; require two registered-face matches. |
| HIGH | Deny login and persist a 15-minute account lockout. |
| CRITICAL | Deny login and persist a 30-minute account lockout. |

One new-IP or trusted-location signal by itself reaches MEDIUM and does not lock the account. Lockouts expire without manual intervention. Requests made during a lock do not extend its expiry. Recent failed attempts age out after 15 minutes, so a temporary lock does not become permanent.

Successful login history is recorded only after face verification completes. Failed passwords, liveness failures, face mismatch, risk denial, and login success are recorded in `login_risk_events`. `login_risk_locks` stores only the hashed actor identifier and lock expiry. Lockout and rate-limit state is in PostgreSQL, so it is shared by backend workers.

## IP and location trust

The app does not trust `X-Forwarded-For`, geolocation databases, or client-supplied location headers. By default it uses the socket peer IP (`request.client.host`). A reverse-proxy integration may set `scope['suraksh_client_ip']` only after validating the proxy and forwarding chain. Access tokens hold a keyed hash of the successful-login IP; requests from a different IP must reauthenticate and pass risk/face verification.

Location scoring is inactive unless trusted server middleware sets an opaque signal in `scope['suraksh_trusted_location']` with `trusted=True`, `source='trusted_middleware'`, and an opaque `location_id`. The app HMACs that identifier with the application secret before storing it. The application currently has no location-signal producer configured, so no location is inferred or scored by default.

## Rate limits and operations

Login is limited to 10 attempts per actor/IP in 15 minutes; face endpoints to 8 per actor/IP in 10 minutes; monitoring endpoints to 180 per actor/IP in 10 minutes. A local in-process window rejects bursts early, while `auth_rate_limit_buckets` is the atomic PostgreSQL limit shared across workers. Bucket identifiers are hashes, not usernames or raw IP strings.

Apply `004_adaptive_risk.sql` after migration 003 to add the trusted-location hash column, temporary-lock table, and shared rate-limit buckets. The migration is additive and preserves existing login events. The unit and API tests mock database or face boundaries; the opt-in PostgreSQL integration tests use a test-only crypto provider and do not invoke external crypto infrastructure.
