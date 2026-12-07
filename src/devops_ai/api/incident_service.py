# Copyright 2026 Rahul Reddy
# Licensed under the Apache License, Version 2.0
"""Service layer coordinating the canonical incident engine, SQLite query index, and API safety."""

from __future__ import annotations

import datetime
import hashlib
import json
import math
import re
import threading
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple
import zlib

from pydantic import ValidationError

from devops_ai.api.db import AuditLogRepository, IncidentIndexRepository, utcnow_iso
from devops_ai.api.security import APIHTTPError

if TYPE_CHECKING:
    from devops_ai.api.auth import AuthenticatedUser
from devops_ai.api.schemas import (
    IncidentDetailResponse,
    IncidentEvidenceCatalogItem,
    IncidentEvidenceResponse,
    IncidentListResponse,
    IncidentRecommendationResponse,
    IncidentRootCauseResponse,
    IncidentStatusHistoryEntry,
    IncidentSummaryItem,
    IncidentTimelineEntryResponse,
)
from devops_ai.core.config import Settings
from devops_ai.core.exceptions import ConcurrencyConflictError, IncidentError
from devops_ai.core.logging import (
    _get_configured_extra_secrets,
    redact_sensitive_text,
    redact_url_credentials,
    scrub_configured_data_structure,
    scrub_secrets,
)
from devops_ai.incident.models import (
    AlertSource,
    Incident,
    IncidentStatus,
    RootCauseHypothesis,
    Severity,
    TimelineEntry,
)
from devops_ai.incident.repository import IncidentRepository, normalize_timestamp
from devops_ai.observability.metrics import record_active_incidents

_INCIDENT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{1,127}$")
_MAX_EVIDENCE_ENTRY_CHARS = 2000
_MAX_TIMELINE_ITEMS = 100
_LOCK_STRIPE_COUNT = 256
_ALLOWED_STATUS_TRANSITIONS: Dict[IncidentStatus, frozenset[IncidentStatus]] = {
    IncidentStatus.DETECTED: frozenset(
        {
            IncidentStatus.CORRELATED,
            IncidentStatus.INVESTIGATING,
            IncidentStatus.ANALYZED,
            IncidentStatus.RESOLVED,
            IncidentStatus.CLOSED,
        }
    ),
    IncidentStatus.CORRELATED: frozenset(
        {
            IncidentStatus.INVESTIGATING,
            IncidentStatus.ANALYZED,
            IncidentStatus.RESOLVED,
            IncidentStatus.CLOSED,
        }
    ),
    IncidentStatus.INVESTIGATING: frozenset(
        {
            IncidentStatus.ANALYZED,
            IncidentStatus.RESOLVED,
            IncidentStatus.CLOSED,
        }
    ),
    IncidentStatus.ANALYZED: frozenset(
        {
            IncidentStatus.INVESTIGATING,
            IncidentStatus.RESOLVED,
            IncidentStatus.CLOSED,
        }
    ),
    IncidentStatus.RESOLVED: frozenset(
        {
            IncidentStatus.INVESTIGATING,
            IncidentStatus.CLOSED,
        }
    ),
    IncidentStatus.CLOSED: frozenset(),
}


def validate_incident_id(incident_id: str) -> str:
    """Validate and normalize incident_id path parameters strictly against traversal/injection."""
    cleaned = incident_id.strip() if isinstance(incident_id, str) else ""
    if not cleaned or ".." in cleaned or not _INCIDENT_ID_RE.fullmatch(cleaned):
        raise APIHTTPError(
            status_code=422,
            code="VALIDATION_ERROR",
            message="Malformed incident identifier.",
        )
    return cleaned


def _iso_utc_index(dt: Any) -> str:
    """Format timestamps cleanly as fixed-width UTC ISO strings for deterministic SQL ordering."""
    return normalize_timestamp(dt).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


class IncidentService:
    """Coordinates incident reads, SQLite index syncing, and locked lifecycle transitions."""

    def __init__(
        self,
        *,
        settings: Settings,
        incident_repo: Optional[IncidentRepository],
        index_repo: IncidentIndexRepository,
        audit_logs: AuditLogRepository,
    ) -> None:
        self.settings = settings
        self._incident_repo = incident_repo
        self._repo_lock = threading.Lock()
        self.index_repo = index_repo
        self.audit_logs = audit_logs
        self._sync_lock = threading.RLock()
        self._last_file_sig: Optional[Tuple[int, int, str]] = None
        self._lock_stripes: List[threading.RLock] = [
            threading.RLock() for _ in range(_LOCK_STRIPE_COUNT)
        ]

    @property
    def incident_repo(self) -> IncidentRepository:
        """Lazily initialize the canonical file-backed IncidentRepository using API settings."""
        if self._incident_repo is None:
            with self._repo_lock:
                if self._incident_repo is None:
                    self._incident_repo = IncidentRepository(
                        storage_dir=self.settings.incident_storage_dir
                    )
        return self._incident_repo

    def _get_incident_lock(self, incident_id: str) -> threading.RLock:
        idx = zlib.crc32(incident_id.encode("utf-8")) % _LOCK_STRIPE_COUNT
        return self._lock_stripes[idx]

    def _scrub_key(self, key: Any, extra_secrets: Optional[List[str]]) -> str:
        raw = str(key)
        if "://" in raw:
            raw = redact_url_credentials(raw)
        raw = (
            redact_sensitive_text(raw, extra_secrets=extra_secrets)
            if extra_secrets
            else scrub_secrets(raw)
        )
        if len(raw) > 256:
            return raw[:256] + "..."
        return raw

    def _sanitize_nested(
        self,
        value: Any,
        *,
        extra_secrets: Optional[List[str]],
        depth: int = 0,
    ) -> Any:
        if depth >= 8:
            return "[TRUNCATED_DEPTH]"
        if isinstance(value, bool):
            return value
        if isinstance(value, float):
            return value if math.isfinite(value) else None
        if isinstance(value, dict):
            out: Dict[str, Any] = {}
            for i, (k, v) in enumerate(value.items()):
                if i >= 200:
                    out["__truncated__"] = f"{len(value) - 200} more keys"
                    break
                out[self._scrub_key(k, extra_secrets)] = self._sanitize_nested(
                    v, extra_secrets=extra_secrets, depth=depth + 1
                )
            return out
        if isinstance(value, (list, tuple)):
            items = [
                self._sanitize_nested(item, extra_secrets=extra_secrets, depth=depth + 1)
                for item in list(value)[:200]
            ]
            return items
        if isinstance(value, str):
            if len(value) > _MAX_EVIDENCE_ENTRY_CHARS:
                return value[:_MAX_EVIDENCE_ENTRY_CHARS] + "... [TRUNCATED]"
            return value
        return value

    def _scrub(self, value: Any) -> Any:
        extra = _get_configured_extra_secrets(settings_getter=lambda: self.settings)
        scrubbed = scrub_configured_data_structure(value, settings_getter=lambda: self.settings)
        return self._sanitize_nested(scrubbed, extra_secrets=extra)

    def _scrub_str(self, value: Optional[str], max_chars: Optional[int] = None) -> Optional[str]:
        if value is None:
            return None
        cleaned = str(self._scrub(str(value)))
        if max_chars is not None and len(cleaned) > max_chars:
            return cleaned[:max_chars] + "... [TRUNCATED]"
        return cleaned

    def _current_file_sig(self) -> Tuple[int, int, str]:
        try:
            st = self.incident_repo.primary_file.stat()
            digest = hashlib.sha256(self.incident_repo.primary_file.read_bytes()).hexdigest()
            return (int(st.st_mtime_ns), int(st.st_size), digest)
        except FileNotFoundError:
            return (-1, 0, "")

    def _extract_sources(self, inc: Incident) -> List[str]:
        seen: List[str] = []
        for a in inc.alerts:
            val = a.source.value
            if val not in seen:
                seen.append(val)
        for t in inc.timeline:
            val = t.source.value
            if val not in seen:
                seen.append(val)
        return seen

    def _to_index_record(
        self,
        inc: Incident,
        existing_meta: Optional[Dict[str, Any]] = None,
        *,
        acknowledged_by: Optional[str] = None,
        acknowledged_at: Optional[str] = None,
        resolved_by: Optional[str] = None,
        closed_by: Optional[str] = None,
    ) -> Dict[str, Any]:
        safe_title = str(self._scrub(inc.title))
        safe_components = [str(self._scrub(c)) for c in inc.components_affected]
        sources = self._extract_sources(inc)

        meta = existing_meta or {}
        raw_lc = inc.metadata.get("_lifecycle") if isinstance(inc.metadata, dict) else None
        lc_meta = raw_lc if isinstance(raw_lc, dict) else {}

        eff_ack_by = (
            acknowledged_by
            if acknowledged_by is not None
            else (meta.get("acknowledged_by") or lc_meta.get("acknowledged_by"))
        )
        eff_ack_at = (
            acknowledged_at
            if acknowledged_at is not None
            else (meta.get("acknowledged_at") or lc_meta.get("acknowledged_at"))
        )
        eff_res_by = (
            resolved_by
            if resolved_by is not None
            else (meta.get("resolved_by") or lc_meta.get("resolved_by"))
        )
        eff_closed_by = (
            closed_by
            if closed_by is not None
            else (meta.get("closed_by") or lc_meta.get("closed_by"))
        )

        if inc.status not in (IncidentStatus.RESOLVED, IncidentStatus.CLOSED):
            eff_res_by = None
        if inc.status != IncidentStatus.CLOSED:
            eff_closed_by = None

        return {
            "incident_id": inc.incident_id,
            "version": int(inc.version),
            "title": safe_title,
            "category": inc.category.value,
            "severity": inc.severity.value,
            "status": inc.status.value,
            "components_json": json.dumps(safe_components, ensure_ascii=False),
            "sources_json": json.dumps(sources, ensure_ascii=False),
            "created_at": _iso_utc_index(inc.created_at),
            "updated_at": _iso_utc_index(inc.updated_at),
            "acknowledged_by": eff_ack_by,
            "acknowledged_at": eff_ack_at,
            "resolved_by": eff_res_by,
            "resolved_at": _iso_utc_index(inc.resolved_at) if inc.resolved_at else None,
            "closed_by": eff_closed_by,
            "closed_at": _iso_utc_index(inc.closed_at) if inc.closed_at else None,
        }

    def sync_index_if_stale(self, force: bool = False) -> None:
        """Incrementally refresh SQLite incident index only when incidents.json changes on disk."""
        with self._sync_lock:
            sig = self._current_file_sig()
            if not force and self._last_file_sig == sig:
                return

            incidents, present_ids = self.incident_repo.list_all_with_present_keys()
            records = [self._to_index_record(inc) for inc in incidents]
            self.index_repo.sync_snapshot(records, synced_at=utcnow_iso(), present_ids=present_ids)
            if self._current_file_sig() == sig:
                self._last_file_sig = sig

    def _get_incident_or_raise(self, cleaned_id: str) -> Incident:
        try:
            return self.incident_repo.get_or_raise(cleaned_id)
        except ValidationError as exc:
            raise IncidentError(f"Stored incident '{cleaned_id}' is malformed: {exc}") from None

    def _sync_active_metrics(self) -> None:
        try:
            record_active_incidents(self.index_repo.active_severity_counts())
        except Exception:
            pass

    def _build_description(self, inc: Incident) -> str:
        if inc.root_cause and inc.root_cause.description:
            return str(self._scrub_str(inc.root_cause.description, max_chars=2000) or "")
        if inc.alerts:
            return str(self._scrub_str(inc.alerts[0].message, max_chars=2000) or "")
        if inc.timeline:
            return str(self._scrub_str(inc.timeline[-1].event, max_chars=2000) or "")
        return str(self._scrub_str(inc.title, max_chars=500) or "")

    def _format_hypothesis(self, hyp: RootCauseHypothesis) -> IncidentRootCauseResponse:
        conf = float(hyp.confidence)
        safe_conf = conf if math.isfinite(conf) else 0.0
        return IncidentRootCauseResponse(
            title=str(self._scrub_str(hyp.title, max_chars=300) or ""),
            description=str(self._scrub_str(hyp.description, max_chars=2000) or ""),
            confidence=safe_conf,
            tier=hyp.tier,
            evidence_refs=[str(self._scrub(ref)) for ref in hyp.evidence_refs[:50]],
            supporting_evidence=[str(self._scrub(item)) for item in hyp.supporting_evidence[:50]],
            inferred_explanations=[
                str(self._scrub(item)) for item in hyp.inferred_explanations[:50]
            ],
            contradicting_evidence=[
                str(self._scrub(item)) for item in hyp.contradicting_evidence[:50]
            ],
            is_confirmed=bool(hyp.is_confirmed),
            is_unsupported=bool(hyp.is_unsupported),
        )

    def _build_detail_response(
        self,
        inc: Incident,
        meta_row: Optional[Dict[str, Any]],
    ) -> IncidentDetailResponse:
        history_rows = self.index_repo.get_history(inc.incident_id, limit=50)
        components = [str(self._scrub(c)) for c in inc.components_affected]
        sources = self._extract_sources(inc)

        related_raw = inc.metadata.get("related_incidents", [])
        related = (
            [str(self._scrub(r)) for r in related_raw[:50]]
            if isinstance(related_raw, (list, tuple))
            else []
        )
        cascade_raw = inc.metadata.get("cascade_chain", [])
        cascade_chain = (
            [str(self._scrub(c)) for c in cascade_raw[:50]]
            if isinstance(cascade_raw, (list, tuple))
            else []
        )

        correlation: Dict[str, Any] = {
            "alert_count": len(inc.alerts),
            "unique_fingerprints": len({a.fingerprint for a in inc.alerts}),
            "cascading_failure": bool(inc.metadata.get("cascading_failure", False)),
            "cascade_chain": cascade_chain,
            "root_cause_precedence": self._scrub(inc.metadata.get("root_cause_precedence")),
        }

        ev_refs: List[str] = []
        for k in list(inc.evidence.evidence_catalog.keys())[:100]:
            safe_k = str(self._scrub(k))
            if safe_k not in ev_refs:
                ev_refs.append(safe_k)
        if inc.root_cause:
            for ref in inc.root_cause.evidence_refs[:50]:
                safe_ref = str(self._scrub(ref))
                if safe_ref not in ev_refs:
                    ev_refs.append(safe_ref)

        timeline_slice = inc.timeline[-_MAX_TIMELINE_ITEMS:]
        timeline_items = [
            IncidentTimelineEntryResponse(
                timestamp=_iso_utc_index(t.timestamp),
                source=t.source.value,
                component=str(self._scrub(t.component)),
                event=str(self._scrub_str(t.event, max_chars=1000) or ""),
                severity=t.severity.value,
            )
            for t in timeline_slice
        ]

        recommendations = [
            IncidentRecommendationResponse(
                action_id=str(self._scrub(rec.action_id)),
                title=str(self._scrub_str(rec.title, max_chars=300) or ""),
                description=str(self._scrub_str(rec.description, max_chars=2000) or ""),
                action_type=rec.action_type,
                risk_level=rec.risk_level.value,
                command=self._scrub_str(rec.command, max_chars=500),
                verification_step=str(self._scrub_str(rec.verification_step, max_chars=1000) or ""),
                advisory_warning=rec.advisory_warning,
            )
            for rec in inc.recommendations[:50]
        ]

        history_items = [
            IncidentStatusHistoryEntry(
                id=int(h["id"]),
                from_status=h.get("from_status"),
                to_status=str(h["to_status"]),
                action=str(h["action"]),
                actor_username=str(h["actor_username"]),
                note=self._scrub_str(h.get("note"), max_chars=1000),
                changed_at=str(h["changed_at"]),
            )
            for h in history_rows
        ]

        created_iso = _iso_utc_index(inc.created_at)
        updated_iso = _iso_utc_index(inc.updated_at)
        resolved_iso = _iso_utc_index(inc.resolved_at) if inc.resolved_at else None
        closed_iso = _iso_utc_index(inc.closed_at) if inc.closed_at else None

        return IncidentDetailResponse(
            incident_id=inc.incident_id,
            version=int(inc.version),
            title=str(self._scrub_str(inc.title, max_chars=500) or ""),
            description=self._build_description(inc),
            category=inc.category.value,
            severity=inc.severity.value,
            status=inc.status.value,
            components_affected=components,
            sources=sources,
            detected_at=created_iso,
            created_at=created_iso,
            updated_at=updated_iso,
            acknowledged_by=meta_row.get("acknowledged_by") if meta_row else None,
            acknowledged_at=meta_row.get("acknowledged_at") if meta_row else None,
            resolved_by=meta_row.get("resolved_by") if meta_row else None,
            resolved_at=resolved_iso,
            closed_by=meta_row.get("closed_by") if meta_row else None,
            closed_at=closed_iso,
            resolution_notes=self._scrub_str(inc.resolution_notes, max_chars=2000),
            correlation=correlation,
            root_cause=self._format_hypothesis(inc.root_cause) if inc.root_cause else None,
            alternative_hypotheses=[
                self._format_hypothesis(h) for h in inc.alternative_hypotheses[:20]
            ],
            recommendations=recommendations,
            evidence_refs=ev_refs,
            related_incidents=related,
            timeline=timeline_items,
            status_history=history_items,
        )

    def list_incidents(
        self,
        *,
        status: Optional[str] = None,
        severity: Optional[str] = None,
        category: Optional[str] = None,
        active_only: bool = False,
        source: Optional[str] = None,
        component: Optional[str] = None,
        since: Optional[datetime.datetime] = None,
        until: Optional[datetime.datetime] = None,
        search: Optional[str] = None,
        sort_by: str = "updated_at",
        sort_order: str = "desc",
        limit: int = 50,
        offset: int = 0,
    ) -> IncidentListResponse:
        """Query incidents from SQLite index with validated parameters and sanitized fields."""
        since_iso = _iso_utc_index(since) if since is not None else None
        until_iso = _iso_utc_index(until) if until is not None else None
        if since_iso is not None and until_iso is not None and since_iso > until_iso:
            raise APIHTTPError(
                status_code=422,
                code="VALIDATION_ERROR",
                message="'since' timestamp must not be later than 'until' timestamp.",
            )

        self.sync_index_if_stale()
        rows, total = self.index_repo.list_incidents(
            status=status,
            severity=severity,
            category=category,
            active_only=active_only,
            source=source,
            component=component,
            since=since_iso,
            until=until_iso,
            search=search,
            sort_by=sort_by,
            sort_order=sort_order,
            limit=limit,
            offset=offset,
        )

        items: List[IncidentSummaryItem] = []
        for row in rows:
            try:
                comps = json.loads(row.get("components_json") or "[]")
            except ValueError:
                comps = []
            try:
                srcs = json.loads(row.get("sources_json") or "[]")
            except ValueError:
                srcs = []
            items.append(
                IncidentSummaryItem(
                    incident_id=str(row["incident_id"]),
                    version=int(row["version"]),
                    title=str(self._scrub_str(row["title"], max_chars=500) or ""),
                    category=str(row["category"]),
                    severity=str(row["severity"]),
                    status=str(row["status"]),
                    components_affected=[str(self._scrub(c)) for c in comps],
                    sources=[str(self._scrub(s)) for s in srcs],
                    created_at=str(row["created_at"]),
                    updated_at=str(row["updated_at"]),
                    acknowledged_by=row.get("acknowledged_by"),
                    acknowledged_at=row.get("acknowledged_at"),
                    resolved_by=row.get("resolved_by"),
                    resolved_at=row.get("resolved_at"),
                    closed_by=row.get("closed_by"),
                    closed_at=row.get("closed_at"),
                )
            )
        return IncidentListResponse(items=items, total=total, limit=limit, offset=offset)

    def get_incident_detail(self, incident_id: str) -> IncidentDetailResponse:
        """Fetch sanitized details for a single incident without mutating stored state."""
        cleaned_id = validate_incident_id(incident_id)
        with self._sync_lock:
            self.sync_index_if_stale()
            inc = self._get_incident_or_raise(cleaned_id)
            meta_row = self.index_repo.get_incident(cleaned_id)
            return self._build_detail_response(inc, meta_row)

    def get_incident_evidence(
        self,
        incident_id: str,
        *,
        limit: int = 50,
        offset: int = 0,
    ) -> IncidentEvidenceResponse:
        """Return bounded, redacted, and paginated incident evidence without leaking secrets."""
        cleaned_id = validate_incident_id(incident_id)
        inc = self._get_incident_or_raise(cleaned_id)
        ev = inc.evidence

        catalog_items = sorted(ev.evidence_catalog.items(), key=lambda item: item[0])
        total = len(catalog_items)
        page_slice = catalog_items[offset : offset + limit]
        catalog_entries = [
            IncidentEvidenceCatalogItem(
                evidence_id=str(self._scrub(eid)),
                summary=str(self._scrub_str(summary, max_chars=_MAX_EVIDENCE_ENTRY_CHARS) or ""),
            )
            for eid, summary in page_slice
        ]

        cap = min(limit, 50)
        if offset == 0:
            log_snippets = [
                str(self._scrub_str(line, max_chars=_MAX_EVIDENCE_ENTRY_CHARS) or "")
                for line in ev.log_snippets[:cap]
            ]
            metric_anomalies: Dict[str, float] = {}
            for k, v in sorted(ev.metric_anomalies.items())[:100]:
                if isinstance(v, bool) or not isinstance(v, (int, float)):
                    continue
                num = float(v)
                if math.isfinite(num):
                    metric_anomalies[str(self._scrub(k))] = num
            container_states = [dict(self._scrub(item)) for item in ev.container_states[:cap]]
            k8s_events = [dict(self._scrub(item)) for item in ev.k8s_events[:cap]]
            probe_failures = [dict(self._scrub(item)) for item in ev.probe_failures[:cap]]
        else:
            log_snippets = []
            metric_anomalies = {}
            container_states = []
            k8s_events = []
            probe_failures = []

        has_evidence = bool(
            ev.evidence_catalog
            or ev.log_snippets
            or ev.metric_anomalies
            or ev.container_states
            or ev.k8s_events
            or ev.probe_failures
        )
        return IncidentEvidenceResponse(
            incident_id=cleaned_id,
            has_evidence=has_evidence,
            total=total,
            limit=limit,
            offset=offset,
            catalog_entries=catalog_entries,
            log_snippets=log_snippets,
            metric_anomalies=metric_anomalies,
            container_states=container_states,
            k8s_events=k8s_events,
            probe_failures=probe_failures,
        )

    def acknowledge_incident(
        self,
        incident_id: str,
        *,
        actor: AuthenticatedUser,
        note: Optional[str] = None,
        expected_version: Optional[int] = None,
        client_ip: Optional[str] = None,
        request_id: Optional[str] = None,
    ) -> IncidentDetailResponse:
        """Record incident acknowledgement idempotently with RBAC, optimistic lock, and audit."""
        cleaned_id = validate_incident_id(incident_id)
        with self._get_incident_lock(cleaned_id), self._sync_lock:
            self.sync_index_if_stale()
            inc = self._get_incident_or_raise(cleaned_id)
            if expected_version is not None and int(inc.version) != expected_version:
                raise ConcurrencyConflictError(
                    cleaned_id, expected=expected_version, actual=int(inc.version)
                )

            if inc.status in (IncidentStatus.RESOLVED, IncidentStatus.CLOSED):
                raise APIHTTPError(
                    status_code=409,
                    code="CONCURRENCY_CONFLICT",
                    message=f"Cannot acknowledge incident '{cleaned_id}' in status '{inc.status.value}'.",
                )

            existing_meta = self.index_repo.get_incident(cleaned_id)
            if existing_meta and existing_meta.get("acknowledged_at"):
                return self._build_detail_response(inc, existing_meta)

            now = datetime.datetime.now(datetime.timezone.utc)
            now_iso = _iso_utc_index(now)
            safe_note = (
                self._scrub_str(note.strip(), max_chars=1000) if note and note.strip() else None
            )
            primary_comp = inc.components_affected[0] if inc.components_affected else "system"
            event_msg = (
                f"Incident acknowledged by {actor.username}: {safe_note}"
                if safe_note
                else f"Incident acknowledged by {actor.username}"
            )
            inc.timeline.append(
                TimelineEntry(
                    timestamp=now,
                    source=AlertSource.MANUAL,
                    component=primary_comp,
                    event=scrub_secrets(event_msg),
                    severity=Severity.INFO,
                )
            )
            raw_lc = inc.metadata.get("_lifecycle") if isinstance(inc.metadata, dict) else None
            lc = dict(raw_lc) if isinstance(raw_lc, dict) else {}
            lc["acknowledged_by"] = actor.username
            lc["acknowledged_at"] = now_iso
            inc.metadata["_lifecycle"] = lc

            prev_status = inc.status.value
            try:
                saved = self.incident_repo.save(inc)
                index_record = self._to_index_record(
                    saved,
                    existing_meta=existing_meta,
                    acknowledged_by=actor.username,
                    acknowledged_at=now_iso,
                )
                saved_meta = self.index_repo.upsert_with_history(
                    index_record,
                    synced_at=utcnow_iso(),
                    history_entry={
                        "from_status": prev_status,
                        "to_status": saved.status.value,
                        "action": "acknowledge",
                        "actor_user_id": actor.user_id,
                        "actor_username": actor.username,
                        "note": safe_note,
                        "request_id": request_id,
                        "changed_at": now_iso,
                    },
                    audit_entry={
                        "actor_user_id": actor.user_id,
                        "actor_username": actor.username,
                        "action": "incident_acknowledge",
                        "resource_type": "incident",
                        "resource_id": cleaned_id,
                        "outcome": "success",
                        "detail": f"status={saved.status.value} version={saved.version}",
                        "client_ip": client_ip,
                        "changed_at": now_iso,
                    },
                )
            finally:
                self._last_file_sig = None

            return self._build_detail_response(saved, saved_meta)

    def update_incident_status(
        self,
        incident_id: str,
        *,
        target_status: str,
        actor: AuthenticatedUser,
        note: Optional[str] = None,
        expected_version: Optional[int] = None,
        client_ip: Optional[str] = None,
        request_id: Optional[str] = None,
    ) -> IncidentDetailResponse:
        """Perform a validated, transactional status transition via PATCH /incidents/{id}."""
        cleaned_id = validate_incident_id(incident_id)
        try:
            new_status = IncidentStatus(target_status)
        except ValueError:
            raise APIHTTPError(
                status_code=422,
                code="VALIDATION_ERROR",
                message=f"Unsupported incident status: '{target_status}'.",
            ) from None

        with self._get_incident_lock(cleaned_id), self._sync_lock:
            self.sync_index_if_stale()
            inc = self._get_incident_or_raise(cleaned_id)
            if expected_version is not None and int(inc.version) != expected_version:
                raise ConcurrencyConflictError(
                    cleaned_id, expected=expected_version, actual=int(inc.version)
                )

            if inc.status == IncidentStatus.CLOSED:
                raise APIHTTPError(
                    status_code=409,
                    code="CONCURRENCY_CONFLICT",
                    message=f"Incident '{cleaned_id}' is CLOSED and cannot transition to '{new_status.value}'.",
                )

            existing_meta = self.index_repo.get_incident(cleaned_id)

            if new_status == inc.status:
                if note and note.strip():
                    raise APIHTTPError(
                        status_code=400,
                        code="INVALID_STATE_TRANSITION",
                        message=f"Incident '{cleaned_id}' is already in status '{inc.status.value}'; supply a target status change to attach a transition note.",
                    )
                return self._build_detail_response(inc, existing_meta)

            allowed_targets = _ALLOWED_STATUS_TRANSITIONS.get(inc.status, frozenset())
            if new_status not in allowed_targets:
                raise APIHTTPError(
                    status_code=400,
                    code="INVALID_STATE_TRANSITION",
                    message=f"Transition from '{inc.status.value}' to '{new_status.value}' is not permitted.",
                )

            now = datetime.datetime.now(datetime.timezone.utc)
            now_iso = _iso_utc_index(now)
            prev_status = inc.status.value
            safe_note = (
                self._scrub_str(note.strip(), max_chars=1000) if note and note.strip() else None
            )

            inc.status = new_status
            acknowledged_by: Optional[str] = (
                existing_meta.get("acknowledged_by") if existing_meta else None
            )
            acknowledged_at: Optional[str] = (
                existing_meta.get("acknowledged_at") if existing_meta else None
            )
            resolved_by: Optional[str] = existing_meta.get("resolved_by") if existing_meta else None
            closed_by: Optional[str] = existing_meta.get("closed_by") if existing_meta else None
            raw_lc = inc.metadata.get("_lifecycle") if isinstance(inc.metadata, dict) else None
            lc = dict(raw_lc) if isinstance(raw_lc, dict) else {}

            if new_status == IncidentStatus.RESOLVED:
                inc.resolved_at = now
                resolved_by = actor.username
                lc["resolved_by"] = resolved_by
                if safe_note:
                    inc.resolution_notes = safe_note
            elif new_status == IncidentStatus.CLOSED:
                inc.closed_at = now
                closed_by = actor.username
                lc["closed_by"] = closed_by
                if inc.resolved_at is None:
                    inc.resolved_at = now
                    resolved_by = resolved_by or actor.username
                    lc["resolved_by"] = resolved_by
                if safe_note:
                    inc.resolution_notes = (
                        f"{inc.resolution_notes}\n[Closed]: {safe_note}"
                        if inc.resolution_notes
                        else f"[Closed]: {safe_note}"
                    )
            elif (
                prev_status == IncidentStatus.RESOLVED
                and new_status == IncidentStatus.INVESTIGATING
            ):
                inc.resolved_at = None
                inc.resolution_notes = None
                resolved_by = None
                acknowledged_by = None
                acknowledged_at = None
                lc.pop("acknowledged_by", None)
                lc.pop("acknowledged_at", None)
                lc.pop("resolved_by", None)
                lc.pop("closed_by", None)

            if lc:
                inc.metadata["_lifecycle"] = lc
            else:
                inc.metadata.pop("_lifecycle", None)

            primary_comp = inc.components_affected[0] if inc.components_affected else "system"
            event_msg = (
                f"Status updated {prev_status} -> {new_status.value} by {actor.username}: {safe_note}"
                if safe_note
                else f"Status updated {prev_status} -> {new_status.value} by {actor.username}"
            )
            inc.timeline.append(
                TimelineEntry(
                    timestamp=now,
                    source=AlertSource.MANUAL,
                    component=primary_comp,
                    event=scrub_secrets(event_msg),
                    severity=Severity.INFO,
                )
            )

            clear_reopen = (
                prev_status == IncidentStatus.RESOLVED
                and new_status == IncidentStatus.INVESTIGATING
            )
            reopen_meta = (
                None
                if clear_reopen
                else {
                    "acknowledged_by": acknowledged_by,
                    "acknowledged_at": acknowledged_at,
                    "resolved_by": resolved_by,
                    "closed_by": closed_by,
                }
            )
            try:
                saved = self.incident_repo.save(inc)
                index_record = self._to_index_record(
                    saved,
                    existing_meta=reopen_meta,
                    resolved_by=resolved_by,
                    closed_by=closed_by,
                )
                saved_meta = self.index_repo.upsert_with_history(
                    index_record,
                    synced_at=utcnow_iso(),
                    history_entry={
                        "from_status": prev_status,
                        "to_status": saved.status.value,
                        "action": "status_update",
                        "actor_user_id": actor.user_id,
                        "actor_username": actor.username,
                        "note": safe_note,
                        "request_id": request_id,
                        "changed_at": now_iso,
                    },
                    audit_entry={
                        "actor_user_id": actor.user_id,
                        "actor_username": actor.username,
                        "action": "incident_status_update",
                        "resource_type": "incident",
                        "resource_id": cleaned_id,
                        "outcome": "success",
                        "detail": f"{prev_status}->{saved.status.value} version={saved.version}",
                        "client_ip": client_ip,
                        "changed_at": now_iso,
                    },
                )
                self._sync_active_metrics()
            finally:
                self._last_file_sig = None

            return self._build_detail_response(saved, saved_meta)

    def resolve_incident(
        self,
        incident_id: str,
        *,
        actor: AuthenticatedUser,
        resolution_summary: Optional[str] = None,
        expected_version: Optional[int] = None,
        client_ip: Optional[str] = None,
        request_id: Optional[str] = None,
    ) -> IncidentDetailResponse:
        """Resolve an incident safely, preserving history and repeated-request idempotency."""
        cleaned_id = validate_incident_id(incident_id)
        with self._get_incident_lock(cleaned_id), self._sync_lock:
            self.sync_index_if_stale()
            inc = self._get_incident_or_raise(cleaned_id)
            if expected_version is not None and int(inc.version) != expected_version:
                raise ConcurrencyConflictError(
                    cleaned_id, expected=expected_version, actual=int(inc.version)
                )

            if inc.status == IncidentStatus.CLOSED:
                raise APIHTTPError(
                    status_code=409,
                    code="CONCURRENCY_CONFLICT",
                    message=f"Incident '{cleaned_id}' is CLOSED and cannot be resolved.",
                )

            existing_meta = self.index_repo.get_incident(cleaned_id)
            if inc.status == IncidentStatus.RESOLVED:
                return self._build_detail_response(inc, existing_meta)

            now = datetime.datetime.now(datetime.timezone.utc)
            now_iso = _iso_utc_index(now)
            prev_status = inc.status.value
            safe_summary = (
                self._scrub_str(resolution_summary.strip(), max_chars=2000)
                if resolution_summary and resolution_summary.strip()
                else None
            )

            inc.status = IncidentStatus.RESOLVED
            inc.resolved_at = now
            if safe_summary:
                inc.resolution_notes = safe_summary

            raw_lc = inc.metadata.get("_lifecycle") if isinstance(inc.metadata, dict) else None
            lc = dict(raw_lc) if isinstance(raw_lc, dict) else {}
            lc["resolved_by"] = actor.username
            inc.metadata["_lifecycle"] = lc

            primary_comp = inc.components_affected[0] if inc.components_affected else "system"
            event_msg = (
                f"Incident resolved by {actor.username}: {safe_summary}"
                if safe_summary
                else f"Incident resolved by {actor.username}"
            )
            inc.timeline.append(
                TimelineEntry(
                    timestamp=now,
                    source=AlertSource.MANUAL,
                    component=primary_comp,
                    event=scrub_secrets(event_msg),
                    severity=Severity.INFO,
                )
            )

            try:
                saved = self.incident_repo.save(inc)
                index_record = self._to_index_record(
                    saved,
                    existing_meta=existing_meta,
                    resolved_by=actor.username,
                )
                saved_meta = self.index_repo.upsert_with_history(
                    index_record,
                    synced_at=utcnow_iso(),
                    history_entry={
                        "from_status": prev_status,
                        "to_status": saved.status.value,
                        "action": "resolve",
                        "actor_user_id": actor.user_id,
                        "actor_username": actor.username,
                        "note": safe_summary,
                        "request_id": request_id,
                        "changed_at": now_iso,
                    },
                    audit_entry={
                        "actor_user_id": actor.user_id,
                        "actor_username": actor.username,
                        "action": "incident_resolve",
                        "resource_type": "incident",
                        "resource_id": cleaned_id,
                        "outcome": "success",
                        "detail": f"{prev_status}->RESOLVED version={saved.version}",
                        "client_ip": client_ip,
                        "changed_at": now_iso,
                    },
                )
                self._sync_active_metrics()
            finally:
                self._last_file_sig = None

            return self._build_detail_response(saved, saved_meta)
