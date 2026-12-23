"""Daily renewal of ACTIVE organization addresses, by proving again what activation proved.

A custom domain is published for seven days and a platform subdomain for ninety. Without a
renewal an institution's site would go dark on its own. Renewal never creates, activates or
moves an address: it only extends one that is active right now, and only when

* custom: the organization's TXT record is still published with this binding's challenge, and
* both kinds: the address answers over public HTTPS, with a valid certificate, with this
  exact organization (the request goes through the address itself, back to this platform).

If either proof fails nothing is written and the current term keeps running, so a real loss of
the domain still ends the publication. DNS and HTTPS happen before the short writer lock, and
the row must not have changed in between (a revocation meanwhile wins).
"""
from __future__ import annotations

import http.client
import json
import secrets
import time
from types import SimpleNamespace
from urllib.parse import urlencode

from services import organization_addresses as addresses
from services import organization_domain_binding as legacy
from services.organization_address_vercel import active_ttl
from services.organization_domain_vercel import MAX_BODY, _PinnedHTTPSConnection, unique_object

DAY = 86400
# Six daily attempts for a seven-day domain; a month of them for a platform subdomain.
RENEW_BEFORE = {"custom": 6 * DAY + DAY // 2, "platform": 30 * DAY}
MAX_PER_RUN = 20


class RenewalNotProven(RuntimeError):
    """A proof is missing; the reason is one of a fixed set of codes."""


def _served_identity(host):
    """What the address answers about itself, over public HTTPS on a pinned public IP."""
    import ipaddress
    import socket
    try:
        ips = [row[4][0] for row in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)]
    except OSError:
        raise RenewalNotProven("dns_unavailable") from None
    if not ips or not all(ipaddress.ip_address(ip).is_global for ip in ips):
        raise RenewalNotProven("dns_not_public")
    conn = _PinnedHTTPSConnection(host, ips[0])
    try:
        conn.request("GET", "/api/public/host-resolution?" + urlencode({"host": host}),
                     headers={"Accept": "application/json", "Accept-Encoding": "identity"})
        answer = conn.getresponse()
        raw = answer.read(MAX_BODY + 1)
        if answer.status != 200 or len(raw) > MAX_BODY:
            raise RenewalNotProven("https_not_confirmed")
        return json.loads(raw, object_pairs_hook=unique_object)
    except RenewalNotProven:
        raise
    except (OSError, http.client.HTTPException, ValueError):
        raise RenewalNotProven("https_unavailable") from None
    finally:
        conn.close()


def _prove(host, kind, challenge, tenant_id, tenant_slug, txt_reader, https_reader):
    if kind == "custom":
        try:
            values = txt_reader(host)
            legacy.validate_dns_values(values)
        except legacy.DomainBindingError:
            raise RenewalNotProven("txt_unavailable") from None
        if not any(secrets.compare_digest("chatboc-domain-verification=" + challenge, value) for value in values):
            raise RenewalNotProven("txt_missing")
    body = https_reader(host)
    tenant = body.get("tenant") if isinstance(body, dict) else None
    if (not isinstance(tenant, dict) or body.get("host") != host
            or tenant.get("id") != tenant_id or tenant.get("slug") != tenant_slug):
        raise RenewalNotProven("https_other_identity")


def due(session, tenant_model, now, config=None):
    """Active v2 addresses close to their end, soonest first."""
    rows = []
    for tenant in session.query(tenant_model).filter(tenant_model.is_active.is_(True)).all():
        if addresses.KEY not in (tenant.configuracion or {}):
            continue
        try:
            slots = addresses.slots(tenant)
            for kind, (row, source) in slots.items():
                if source != "v2" or not addresses.active(tenant, kind, row, source, now, config):
                    continue
                ends = row["platform_valid_until"] if kind == "platform" else min(row["dns_valid_until"], row["platform_valid_until"])
                if ends - now <= RENEW_BEFORE[kind]:
                    rows.append((ends, tenant.id, tenant.slug, kind, row["host"], row["challenge"], addresses.revision(tenant)))
        except legacy.DomainBindingError:
            continue
    return sorted(rows)[:MAX_PER_RUN]


def _extend(session, tenant_model, audit_model, *, tenant_id, kind, host, expected_revision, proven_at, config, clock):
    legacy.lock_address_writers(session)
    tenant = (session.query(tenant_model).filter_by(id=tenant_id).populate_existing()
              .with_for_update(of=tenant_model).one_or_none())
    now = clock()
    if tenant is None or addresses.revision(tenant) != expected_revision:
        raise RenewalNotProven("changed_meanwhile")
    row, source = addresses.slots(tenant)[kind]
    if (source != "v2" or row["host"] != host or not addresses.active(tenant, kind, row, source, now, config)
            or not 0 <= now - proven_at <= 60):
        raise RenewalNotProven("changed_meanwhile")
    addresses.assert_available(session, tenant_model, tenant, kind, host)
    # The proof cycle starts over at this proof, so the stored record keeps the exact shape and
    # invariants activation wrote (a previous release can still read it after a rollback).
    row.update(requested_at=proven_at, request_expires_at=proven_at + addresses.REQUEST_TTL,
               platform_verified_at=proven_at, platform_valid_until=proven_at + active_ttl(kind))
    if kind == "custom":
        row.update(challenge_expires_at=proven_at + addresses.REQUEST_TTL, dns_verified_at=proven_at,
                   dns_valid_until=proven_at + legacy.VERIFICATION_TTL)
    addresses._persist(session, tenant, SimpleNamespace(id=None), audit_model, row, kind=kind, source=source,
                       operation="renew", config=config, now=now,
                       evidence={"proven_at": proven_at, "valid_until": row["platform_valid_until"],
                                 "txt": kind == "custom", "https": True})


def run_renewal(session, tenant_model, audit_model, *, config=None, txt_reader=None, https_reader=None, clock=None):
    clock = clock or (lambda: int(time.time()))
    txt_reader, https_reader = txt_reader or legacy.read_dns_txt, https_reader or _served_identity
    pending = due(session, tenant_model, clock(), config)
    session.rollback()  # nothing stays open while the network is consulted
    report = []
    for ends, tenant_id, slug, kind, host, challenge, revision in pending:
        try:
            proven_at = clock()
            _prove(host, kind, challenge, tenant_id, slug, txt_reader, https_reader)
            _extend(session, tenant_model, audit_model, tenant_id=tenant_id, kind=kind, host=host,
                    expected_revision=revision, proven_at=proven_at, config=config, clock=clock)
            state, reason = "renewed", None
        except RenewalNotProven as exc:
            session.rollback()
            state, reason = "not_renewed", str(exc)
        except Exception:
            session.rollback()
            state, reason = "not_renewed", "save_unconfirmed"
        report.append({"host": host, "kind": kind, "state": state, "reason": reason,
                       "days_left": max(0, (ends - clock()) // DAY)})
    return report
