"""Shift handover, sign-off sealing and out-of-database seal reconciliation.

Rules implemented here
======================
Ordering of concurrent handovers and sign-offs
----------------------------------------------
Both a handover and a confirmed sign-off first take the exclusive lock on the
single ``business_shift_state`` row, and only then touch sign-off rows.  The
transaction that acquires that lock first is ordered first.  Therefore:

* a sign-off whose transaction commits before the handover is belongs to the
  shift that is being handed over and is captured by its seal;
* a sign-off whose transaction acquires the lock only after the handover belongs
  to the newly opened shift (Interval: ``close < sign-off``);
* once a handover has sealed a shift, that shift never accepts another sign-off,
  because the review path always re-reads the current shift under the same lock.

When a seal may be issued
-------------------------
A seal covers a closed shift only.  Handover and sealing are one atomic
transaction: the seal document is generated from the shift's sign-offs and
persisted at the moment the shift is closed, and the next shift is opened in the
same transaction.  An active shift therefore cannot be sealed and returns 409.
``POST /shifts/{id}/seal`` and ``GET /shifts/{id}/seal`` replay the document
stored at sealing time byte-for-byte, so a retry after a dropped connection
returns the original seal instead of a new one.

Seal document
-------------
``seal_digest`` is the SHA-256 of the seal document (UTF-8, sorted keys, no extra
whitespace) computed without the ``seal_digest`` key itself.  Each signature
entry carries ``report_digest`` recomputed from the stored report, so altering a
report cannot hide behind a stale digest column.

Audit reconciliation
--------------------
The auditor keeps a copy of the seal outside the database.  ``verify`` compares
that held copy with the live rows and reports exactly one of:

* ``未封存`` — the library has no seal for the shift, so there is nothing to
  reconcile;
* ``核对通过`` — every sealed sign-off still exists unchanged;
* ``核对不符`` — a sealed sign-off was deleted or edited, an unexpected sign-off
  appeared in the shift, or the held copy diverges from the stored seal.
"""

import hashlib

from fastapi import HTTPException
from sqlalchemy import func, select

from src.config.settings import engine
from src.constants.workflow import SealStatus, ShiftStatus
from src.models.tables import audit, evidence, shift_state, shifts
from src.utils.encoding import canonical
from src.utils.time import utc_time

STATE_ROW = 1
INITIAL_SHIFT_NAME = "早班"
_BOOTSTRAP_LOCK = 5305


# --------------------------------------------------------------------------- helpers

def _digest(document):
    return hashlib.sha256(canonical(document)).hexdigest()


def _log(conn, actor, action, reference):
    conn.execute(audit.insert().values(actor=actor, action=action, reference=str(reference), created_at=utc_time()))


def _shift(conn, identity, lock=False):
    statement = select(shifts).where(shifts.c.id == identity)
    if lock:
        statement = statement.with_for_update()
    row = conn.execute(statement).mappings().first()
    if row is None:
        raise HTTPException(404, "找不到该班次")
    return dict(row)


def _signature_rows(conn, shift_id):
    """Confirmed sign-offs of one shift, in a deterministic order."""
    rows = conn.execute(
        select(evidence.c.id, evidence.c.run_id, evidence.c.reviewer, evidence.c.review_note,
               evidence.c.reviewed_at, evidence.c.report)
        .where(evidence.c.shift_id == shift_id, evidence.c.reviewed_at.is_not(None))
        .order_by(evidence.c.reviewed_at, evidence.c.id)
    ).mappings().all()
    return [{
        "evidence_id": row["id"],
        "run_id": row["run_id"],
        "reviewer": row["reviewer"],
        "review_note": row["review_note"],
        "reviewed_at": row["reviewed_at"],
        # Recompute from the report itself: a stale digest column cannot hide an edit.
        "report_digest": hashlib.sha256(canonical(row["report"])).hexdigest(),
    } for row in rows]


def _seal_document(shift, signatures, closed_at, sealed_at, sealed_by):
    document = {
        "shift_id": shift["id"],
        "shift_name": shift["name"],
        "opened_at": shift["opened_at"],
        "closed_at": closed_at,
        "sealed_at": sealed_at,
        "sealed_by": sealed_by,
        "signature_count": len(signatures),
        "signatures": signatures,
    }
    return {**document, "seal_digest": _digest(document)}


def _summary(row, signature_count, current_id):
    return {
        "id": row["id"],
        "name": row["name"],
        "status": row["status"],
        "current": row["id"] == current_id,
        "opened_at": row["opened_at"],
        "closed_at": row["closed_at"],
        "sealed_at": row["seal_issued_at"],
        "sealed_by": row["sealed_by"],
        "seal_digest": row["seal_digest"],
        "signature_count": signature_count,
    }


def _bootstrap(conn):
    """Create the initial shift once, adopting any sign-offs written before shifts existed."""
    if conn.dialect.name == "postgresql":
        conn.exec_driver_sql(f"SELECT pg_advisory_xact_lock({_BOOTSTRAP_LOCK})")
    existing = conn.execute(select(shift_state.c.current_shift_id)
                            .where(shift_state.c.id == STATE_ROW)).scalar_one_or_none()
    if existing is not None:
        return existing
    shift_id = conn.execute(shifts.insert().values(
        name=INITIAL_SHIFT_NAME, opened_at=utc_time(), status=ShiftStatus.ACTIVE,
    )).inserted_primary_key[0]
    conn.execute(shift_state.insert().values(id=STATE_ROW, current_shift_id=shift_id))
    conn.execute(evidence.update()
                 .where(evidence.c.reviewed_at.is_not(None), evidence.c.shift_id.is_(None))
                 .values(shift_id=shift_id))
    _log(conn, "system", "open_shift", shift_id)
    return shift_id


def ensure_schema():
    """Add the shift column to a pre-existing evidence table (demo upgrade path)."""
    if engine.dialect.name != "postgresql":
        return
    with engine.begin() as conn:
        conn.exec_driver_sql("ALTER TABLE business_evidence ADD COLUMN IF NOT EXISTS shift_id integer")
        conn.exec_driver_sql("CREATE INDEX IF NOT EXISTS business_evidence_shift_id_idx ON business_evidence (shift_id)")


def ensure_state():
    """Create the current shift and state row when the deployment is still empty."""
    with engine.begin() as conn:
        _bootstrap(conn)


def assign_shift(conn):
    """Bind the sign-off written in this transaction to the current shift.

    Takes the same exclusive lock as a handover, which is what linearises the two.
    ``conn`` must already be inside a transaction.
    """
    current = conn.execute(select(shift_state.c.current_shift_id)
                           .where(shift_state.c.id == STATE_ROW)
                           .with_for_update()).scalar_one_or_none()
    if current is None:
        current = _bootstrap(conn)
    return current


def _state(conn):
    return conn.execute(select(shift_state.c.current_shift_id)
                        .where(shift_state.c.id == STATE_ROW)).scalar_one_or_none()


def _signature_counts(conn):
    return dict(conn.execute(
        select(evidence.c.shift_id, func.count())
        .where(evidence.c.reviewed_at.is_not(None), evidence.c.shift_id.is_not(None))
        .group_by(evidence.c.shift_id)
    ).all())


# --------------------------------------------------------------------------- reading

def list_shifts():
    with engine.connect() as conn:
        current = _state(conn)
        counts = _signature_counts(conn)
        rows = conn.execute(select(shifts).order_by(shifts.c.id)).mappings().all()
    return {
        "current_shift_id": current,
        "shifts": [_summary(dict(row), counts.get(row["id"], 0), current) for row in rows],
    }


# --------------------------------------------------------------------------- handover

def handover(actor, name=None, request_id=None):
    """Close the current shift, seal it, and open the next shift in one transaction.

    ``request_id`` makes the call replay-safe: repeating the same handover returns
    the original closed shift, its original seal, and the originally opened shift
    instead of closing another shift.
    """
    request = (request_id or "").strip() or None
    if request is not None and len(request) > 36:
        raise HTTPException(422, "交班请求编号不能超过 36 个字符")
    wanted = (name or "").strip()
    if len(wanted) > 80:
        raise HTTPException(422, "班次名称不能超过 80 个字符")
    with engine.begin() as conn:
        # Lock the shift state before anything else, then re-check the request id
        # under the lock so concurrent retries of the same handover replay instead
        # of closing two shifts.
        current_id = assign_shift(conn)
        if request is not None:
            replayed = conn.execute(select(shifts).where(shifts.c.request_token == request)
                                    ).mappings().first()
            if replayed is not None:
                opened = _shift(conn, replayed["next_shift_id"]) if replayed["next_shift_id"] else None
                counts = _signature_counts(conn)
                current = _state(conn)
                return {
                    "closed_shift": _summary(dict(replayed), counts.get(replayed["id"], 0), current),
                    "opened_shift": _summary(opened, counts.get(opened["id"], 0), current) if opened else None,
                    "current_shift_id": current,
                    "seal": replayed["seal"],
                    "seal_digest": replayed["seal_digest"],
                    "replayed": True,
                }
        current = _shift(conn, current_id, lock=True)
        if current["status"] != ShiftStatus.ACTIVE or current["closed_at"] is not None:
            raise HTTPException(409, "当前班次已经交班")
        closed_at = utc_time()
        signatures = _signature_rows(conn, current_id)
        document = _seal_document(current, signatures, closed_at, closed_at, actor)
        conn.execute(shifts.update().where(shifts.c.id == current_id).values(
            status=ShiftStatus.SEALED, closed_at=closed_at, seal=document,
            seal_digest=document["seal_digest"], sealed_by=actor, seal_issued_at=closed_at,
            request_token=request))
        next_id = conn.execute(shifts.insert().values(
            name=wanted or f"第{current_id + 1}班", opened_at=closed_at,
            status=ShiftStatus.ACTIVE)).inserted_primary_key[0]
        conn.execute(shifts.update().where(shifts.c.id == current_id).values(next_shift_id=next_id))
        conn.execute(shift_state.update().where(shift_state.c.id == STATE_ROW).values(current_shift_id=next_id))
        _log(conn, actor, "handover", current_id)
        closed = _shift(conn, current_id)
        opened = _shift(conn, next_id)
        counts = _signature_counts(conn)
    return {
        "closed_shift": _summary(closed, counts.get(closed["id"], 0), opened["id"]),
        "opened_shift": _summary(opened, counts.get(opened["id"], 0), opened["id"]),
        "current_shift_id": opened["id"],
        "seal": document,
        "seal_digest": document["seal_digest"],
        "replayed": False,
    }


# --------------------------------------------------------------------------- sealing

def issue_seal(shift_id, actor):
    """Issue (or replay) the seal of a closed shift.

    Replays return exactly the document stored at sealing time, so a client that
    lost the response can retrieve the original seal again.
    """
    with engine.begin() as conn:
        row = _shift(conn, shift_id, lock=True)
        if row["seal"] is not None:
            return {"seal": row["seal"], "seal_digest": row["seal_digest"], "replayed": True}
        if row["status"] == ShiftStatus.ACTIVE:
            raise HTTPException(409, "本班尚未交班，不能封存")
        # Defensive repair of a sealed shift whose stored document is missing.
        sealed_at = utc_time()
        signatures = _signature_rows(conn, shift_id)
        document = _seal_document(row, signatures, row["closed_at"], sealed_at, actor)
        conn.execute(shifts.update().where(shifts.c.id == shift_id).values(
            status=ShiftStatus.SEALED, seal=document, seal_digest=document["seal_digest"],
            sealed_by=actor, seal_issued_at=sealed_at))
        _log(conn, actor, "seal", shift_id)
    return {"seal": document, "seal_digest": document["seal_digest"], "replayed": False}


def read_seal(shift_id):
    with engine.connect() as conn:
        row = _shift(conn, shift_id)
    if row["seal"] is None:
        raise HTTPException(409, "该班次尚未封存")
    return {"seal": row["seal"], "seal_digest": row["seal_digest"], "replayed": True}


# --------------------------------------------------------------------------- audit

def _normalise(value):
    """Reduce a signature to the fields covered by the seal."""
    return {
        "evidence_id": value.get("evidence_id"),
        "run_id": value.get("run_id"),
        "reviewer": value.get("reviewer"),
        "review_note": value.get("review_note"),
        "reviewed_at": value.get("reviewed_at"),
        "report_digest": value.get("report_digest"),
    }


def _compare(held, live):
    """Return the differences between a held signature list and the live rows."""
    differences = []
    held_by_id = {}
    for item in held:
        if not isinstance(item, dict):
            differences.append({"kind": "封签格式", "detail": "封签中的签署记录须为对象。"})
            continue
        identity = item.get("evidence_id")
        if identity in held_by_id:
            differences.append({"kind": "封签格式", "detail": f"封签重复列出签署 {identity}。"})
            continue
        held_by_id[identity] = item
    live_by_id = {item["evidence_id"]: item for item in live}

    for identity, item in held_by_id.items():
        current = live_by_id.get(identity)
        if current is None:
            differences.append({
                "kind": "签署缺失", "evidence_id": identity,
                "detail": "封签列有该签署，库内已查不到，疑似被删除。",
            })
            continue
        held_record, live_record = _normalise(item), _normalise(current)
        changed = [field for field in held_record if held_record[field] != live_record[field]]
        if changed:
            differences.append({
                "kind": "签署改动", "evidence_id": identity, "fields": changed,
                "detail": "库内签署与封签留底不一致：" + "、".join(changed) + "。",
            })

    for identity in sorted(set(live_by_id) - set(held_by_id), key=lambda value: str(value)):
        differences.append({
            "kind": "签署多余", "evidence_id": identity,
            "detail": "库内该班次存在封签之外的签署，疑似封存后新增。",
        })
    return differences


def verify(held=None, shift_id=None):
    """Reconcile a held seal (or the stored seal) against the live database.

    ``status`` is one of 未封存 / 核对通过 / 核对不符; ``code`` carries the same
    value as an English enum for programmatic callers.
    """
    if held is not None and not isinstance(held, dict):
        raise HTTPException(422, "封签须为 JSON 对象")
    identity = held.get("shift_id", shift_id) if held is not None else shift_id
    try:
        identity = int(identity)
    except (TypeError, ValueError):
        identity = None

    base = {"shift_id": identity, "checked_at": utc_time(), "differences": [], "messages": []}

    def unsealed(detail):
        return {**base, "status": SealStatus.UNSEALED, "code": "unsealed",
                "sealed": False, "messages": [detail]}

    def mismatch(detail, differences):
        return {**base, "status": SealStatus.MISMATCH, "code": "mismatch",
                "sealed": True, "differences": differences, "messages": [detail]}

    if identity is None:
        return unsealed("封签缺少班次编号，无法核对。")

    with engine.connect() as conn:
        row = conn.execute(select(shifts).where(shifts.c.id == identity)).mappings().first()
        stored = dict(row["seal"]) if row is not None and row["seal"] is not None else None
        live = _signature_rows(conn, identity) if stored is not None else []

    if stored is None:
        if held is not None:
            return mismatch("库内没有该班次的封存记录，无法核对留底封签。",
                            [{"kind": "封签不符", "detail": "库内查无该班次封存记录。"}])
        return unsealed("库内没有该班次的封存记录。")

    reference = held if held is not None else stored
    differences = []

    # 1. A held copy must carry a valid integrity digest of its own content.
    if held is not None:
        body = {key: value for key, value in held.items() if key != "seal_digest"}
        if _digest(body) != held.get("seal_digest"):
            differences.append({"kind": "封签校验码",
                                "detail": "封签自身校验码不符，留底可能被改动或损坏。"})

    # 2. The held copy and the seal kept in the database must be the same document.
    if canonical(reference) != canonical(stored):
        differences.append({"kind": "封签不符", "detail": "库内封签与手中留底不一致。"})

    # 3. Every sign-off covered by the seal must still exist unchanged.
    signatures = reference.get("signatures")
    if not isinstance(signatures, list):
        differences.append({"kind": "封签格式", "detail": "封签缺少签署记录清单。"})
        signatures = []
    differences.extend(_compare(signatures, live))

    # 4. Basic identity fields must agree as well.
    for field, label in (("shift_name", "班次名称"), ("closed_at", "交班时间"),
                         ("signature_count", "签署数")):
        if reference.get(field) != stored.get(field):
            differences.append({"kind": "封签不符", "detail": f"{label}与库内封签不一致。"})

    if not differences:
        return {
            **base,
            "status": SealStatus.VERIFIED,
            "code": "verified",
            "sealed": True,
            "signature_count": len(live),
            "messages": ["封签与库内签署记录逐条一致。"],
        }
    return mismatch("封签与库内签署记录存在不符，请核查签署记录。", differences)
