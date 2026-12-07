# Incident Management Backend API Reference (`/api/v1/incidents`)

Versioned REST endpoints exposing the hardened DevOps AI incident engine (`IncidentRepository`, deterministic/AI RCA outputs, and advisory remediation) backed by a synchronized SQLite WAL query index and immutable status transition history.

## Authentication, CSRF, and RBAC Matrix

All endpoints require an active signed HttpOnly session cookie (`devops_ai_session`). State-changing endpoints (`POST`, `PATCH`) also require a trusted `Origin`/`Referer` header and a valid session-bound `X-CSRF-Token` header. All `/api/v1/incidents*` responses carry `Cache-Control: no-store`.

| Method & Path | Permission | Viewer | Operator | Admin | CSRF Required |
|---|---|---:|---:|---:|---:|
| `GET /api/v1/incidents` | `incidents:read` | Yes | Yes | Yes | No |
| `GET /api/v1/incidents/{incident_id}` | `incidents:read` | Yes | Yes | Yes | No |
| `GET /api/v1/incidents/{incident_id}/evidence` | `incidents:read` | Yes | Yes | Yes | No |
| `POST /api/v1/incidents/{incident_id}/acknowledge` | `incidents:write` | No | Yes | Yes | Yes |
| `PATCH /api/v1/incidents/{incident_id}` | `incidents:write` | No | Yes | Yes | Yes |
| `POST /api/v1/incidents/{incident_id}/resolve` | `incidents:write` | No | Yes | Yes | Yes |

## Incident Lifecycle & Permitted Status Transitions

The API uses the canonical `IncidentStatus` vocabulary:
- Active states: `DETECTED`, `CORRELATED`, `INVESTIGATING`, `ANALYZED`
- Resolution states: `RESOLVED` (reopenable only to `INVESTIGATING` via API, or finalized to `CLOSED`), `CLOSED` (terminal; immutable)

| Current Status | Allowed `PATCH` Targets |
|---|---|
| `DETECTED` | `CORRELATED`, `INVESTIGATING`, `ANALYZED`, `RESOLVED`, `CLOSED` |
| `CORRELATED` | `INVESTIGATING`, `ANALYZED`, `RESOLVED`, `CLOSED` |
| `INVESTIGATING` | `ANALYZED`, `RESOLVED`, `CLOSED` |
| `ANALYZED` | `INVESTIGATING`, `RESOLVED`, `CLOSED` |
| `RESOLVED` | `INVESTIGATING`, `CLOSED` |
| `CLOSED` | *(none — returns `409 CONCURRENCY_CONFLICT`)* |

- `POST /acknowledge` records `acknowledged_by` and `acknowledged_at` on active incidents (`DETECTED`, `CORRELATED`, `INVESTIGATING`, `ANALYZED`) and is idempotent on repeated calls. It returns `409` for `RESOLVED` or `CLOSED` incidents.
- `POST /resolve` transitions active incidents to `RESOLVED`, sets `resolved_by` and `resolved_at`, optionally saves `resolution_summary` to `resolution_notes`, and updates active-incident Prometheus gauges. Repeated calls on `RESOLVED` are idempotent; calls on `CLOSED` return `409`.
- `PATCH /api/v1/incidents/{incident_id}` rejects any mutation once `status` is `CLOSED` (`409 CONCURRENCY_CONFLICT`, including `status: "CLOSED"`). Setting `status` to `RESOLVED` sets `resolved_by`/`resolved_at` and overwrites `resolution_notes` if `note` is provided; setting `status` to `CLOSED` sets `closed_by`/`closed_at` (and `resolved_by`/`resolved_at` if unset) and appends `[Closed]: {note}` if `note` is provided. Reopening `RESOLVED -> INVESTIGATING` clears `resolved_by`, `resolved_at`, `resolution_notes`, `acknowledged_by`, and `acknowledged_at`. Same-status `PATCH` without a `note` is idempotent; supplying a `note` on a same-status `PATCH` returns `400 INVALID_STATE_TRANSITION`.
- All write endpoints accept optional `expected_version` for optimistic concurrency control (`409 CONCURRENCY_CONFLICT` on mismatch). `PATCH` uses `extra="forbid"` and rejects direct edits to `severity`, `root_cause`, or `evidence` (`422 VALIDATION_ERROR`).

---

## Endpoints

### 1. List Incidents
`GET /api/v1/incidents`

**Query Parameters (validated):**
- `limit` (`1..100`, default `50`) and `offset` (`0..100000`, default `0`)
- `status`: `DETECTED | CORRELATED | INVESTIGATING | ANALYZED | RESOLVED | CLOSED`
- `severity`: `INFO | LOW | MEDIUM | HIGH | CRITICAL`
- `category`: `INFRASTRUCTURE | CONTAINER | APPLICATION | NETWORK | PROVIDER | UNKNOWN`
- `active_only` (`bool`, default `false`)
- `source`: `LOGS | METRICS | HEALTH_PROBE | DOCKER | KUBERNETES | MANUAL`
- `component` (`1..128` chars substring match)
- `since`, `until` (UTC ISO-8601 timestamps filtering `updated_at`; `since > until` returns `422`)
- `q` (`1..128` chars case-insensitive search on `title` or `incident_id`)
- `sort_by`: `updated_at | created_at | severity | status` (default `updated_at`)
- `sort_order`: `asc | desc` (default `desc`, deterministic tie-breaker `incident_id ASC`)

Queries run directly against indexed SQLite (`incidents` table) with incremental sync when `incidents.json` changes on disk.

**Example Response (`200 OK`):**
```json
{
  "items": [
    {
      "incident_id": "INC-20261206-0001",
      "version": 2,
      "title": "API Gateway 5xx spike",
      "category": "NETWORK",
      "severity": "HIGH",
      "status": "INVESTIGATING",
      "components_affected": ["api-gateway"],
      "sources": ["LOGS"],
      "created_at": "2026-12-06T10:00:00.000000Z",
      "updated_at": "2026-12-06T10:05:00.000000Z",
      "acknowledged_by": "op_user",
      "acknowledged_at": "2026-12-06T10:03:00.000000Z",
      "resolved_by": null,
      "resolved_at": null,
      "closed_by": null,
      "closed_at": null
    }
  ],
  "total": 1,
  "limit": 50,
  "offset": 0
}
```

### 2. Incident Details
`GET /api/v1/incidents/{incident_id}`

Returns sanitized incident details including `description`, `detected_at`, correlation summary, Tier 1/Tier 2 RCA (`root_cause`, `alternative_hypotheses`), advisory `recommendations`, `evidence_refs`, `related_incidents`, bounded `timeline`, and immutable SQLite `status_history` (ordered reverse-chronologically, newest first). Raw `alerts[].raw_data` and unallowlisted internal metadata are excluded and secret values are redacted.

### 3. Incident Evidence
`GET /api/v1/incidents/{incident_id}/evidence?limit=50&offset=0`

Returns paginated, length-bounded, secret-redacted `catalog_entries` alongside bounded `log_snippets`, `metric_anomalies`, `container_states`, `k8s_events`, and `probe_failures`. Returns `200 OK` with `has_evidence: false` when no evidence is attached.

### 4. Acknowledge Incident
`POST /api/v1/incidents/{incident_id}/acknowledge`

**Optional Request Body:**
```json
{
  "note": "On-call reviewing gateway pod logs",
  "expected_version": 1
}
```

### 5. Update Incident Status
`PATCH /api/v1/incidents/{incident_id}`

**Request Body:**
```json
{
  "status": "INVESTIGATING",
  "note": "Isolating upstream database pool",
  "expected_version": 2
}
```

### 6. Resolve Incident
`POST /api/v1/incidents/{incident_id}/resolve`

**Optional Request Body:**
```json
{
  "resolution_summary": "Scaled worker pool and verified latency recovery.",
  "expected_version": 3
}
```

---

## Error Envelope & HTTP Status Codes

Errors use the standard API envelope:
```json
{
  "error": {
    "code": "CONCURRENCY_CONFLICT",
    "message": "Concurrency conflict updating incident 'INC-20261206-0001'...",
    "request_id": "2c8b2f10-..."
  }
}
```

- `400 INVALID_STATE_TRANSITION`: Lifecycle state change disallowed from current status.
- `401 AUTHENTICATION_REQUIRED` / `INVALID_SESSION`: Missing or expired session cookie.
- `403 FORBIDDEN` / `CSRF_ORIGIN_REJECTED` / `CSRF_TOKEN_INVALID`: Insufficient RBAC permissions or CSRF check failure.
- `404 INCIDENT_NOT_FOUND`: Unknown incident identifier.
- `409 CONCURRENCY_CONFLICT`: Optimistic `version` mismatch or mutation attempted on a `RESOLVED`/`CLOSED` incident where disallowed.
- `422 VALIDATION_ERROR`: Malformed `incident_id`, invalid query bounds (`limit`, `offset`, `since > until`), or unknown request body fields.

---

## Local Testing

Run the incident API, database, auth, and foundation suites:
```powershell
$env:PYTHONPATH="src"
python -m pytest -p no:cacheprovider -vv tests/test_api_incidents.py tests/test_api_jobs_and_db.py tests/test_api_auth.py tests/test_api_foundation.py
```
