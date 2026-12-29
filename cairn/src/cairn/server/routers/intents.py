from fastapi import APIRouter, HTTPException

from cairn.dispatcher.collaboration.phase import project_gate
from cairn.server.db import get_conn
from cairn.server.models import (
    AdviseRequest,
    ConcludeRequest,
    ConcludeResponse,
    CreateIntentRequest,
    Fact,
    HeartbeatRequest,
    Intent,
    ReviewLedgerRequest,
    SupersedeRequest,
)
from cairn.server.services import (
    check_project_active,
    get_claimable_open_intent_or_404,
    get_intent_or_404,
    get_releasable_open_intent_or_404,
    intent_to_model,
    next_fact_id,
    next_intent_id,
    utcnow,
    validate_facts_exist,
    validate_intent_creator_worker,
    validate_goal_not_in_sources,
)

router = APIRouter(tags=["intents"])


def _close_requested_supersede(conn, project_id: str, intent_id: str, now: str) -> bool:
    """领取一张已有待执行 supersede、且当前无人持有的工作单时，直接关闭它。"""
    updated = conn.execute(
        """
        UPDATE intents
        SET worker = NULL,
            superseded_at = ?,
            superseded_reason = supersede_requested_reason,
            review_ledger_revision = supersede_requested_revision
        WHERE id = ? AND project_id = ?
          AND to_fact_id IS NULL
          AND superseded_at IS NULL
          AND supersede_requested_at IS NOT NULL
          AND worker IS NULL
        """,
        (now, intent_id, project_id),
    )
    return updated.rowcount == 1


@router.post(
    "/projects/{project_id}/intents",
    response_model=Intent,
    status_code=201,
)
def create_intent(project_id: str, body: CreateIntentRequest):
    with get_conn() as conn:
        check_project_active(conn, project_id)
        validate_facts_exist(conn, project_id, body.from_)
        validate_goal_not_in_sources(body.from_)
        validate_intent_creator_worker(body.creator, body.worker)

        now = utcnow()
        iid = next_intent_id(conn, project_id)
        claimed = body.worker is not None
        conn.execute(
            "INSERT INTO intents (id, project_id, to_fact_id, description, creator, worker, last_heartbeat_at, created_at, concluded_at, source_next) VALUES (?, ?, NULL, ?, ?, ?, ?, ?, NULL, ?)",
            (
                iid,
                project_id,
                body.description,
                body.creator,
                body.worker,
                now if claimed else None,
                now,
                body.source_next,
            ),
        )
        for fid in body.from_:
            conn.execute(
                "INSERT INTO intent_sources (intent_id, project_id, fact_id) VALUES (?, ?, ?)",
                (iid, project_id, fid),
            )

        return Intent(
            id=iid,
            **{"from": body.from_},
            to=None,
            description=body.description,
            creator=body.creator,
            worker=body.worker,
            last_heartbeat_at=now if claimed else None,
            created_at=now,
            concluded_at=None,
            source_next=body.source_next,
        )


def _holder_may_finish(gate, row, body: HeartbeatRequest) -> bool:
    """排空时现持有者可以续约，把已经开始的工作写完。新领取仍然关闭。"""
    return (
        row["worker"] == body.worker
        and gate.phase == "draining"
        and gate.writes_open
        and body.phase_epoch == gate.epoch
    )


@router.post(
    "/projects/{project_id}/intents/{intent_id}/heartbeat",
    response_model=Intent,
)
def heartbeat(project_id: str, intent_id: str, body: HeartbeatRequest):
    with get_conn() as conn:
        check_project_active(conn, project_id)
        row = get_intent_or_404(conn, project_id, intent_id)
        gate = project_gate(project_id)
        if gate is not None and not _holder_may_finish(gate, row, body):
            refused = gate.admit_claim(body.phase_epoch)
            if refused:
                raise HTTPException(409, refused)
        if row["to_fact_id"] is not None:
            raise HTTPException(409, "Intent already concluded")
        if row["superseded_at"] is not None:
            raise HTTPException(409, "Intent already superseded")
        now = utcnow()
        if row["supersede_requested_at"] is not None and row["worker"] != body.worker:
            if row["worker"] is None and _close_requested_supersede(conn, project_id, intent_id, now):
                raise HTTPException(409, "Intent superseded")
            if row["worker"] is not None:
                raise HTTPException(409, "Intent is currently claimed")
            raise HTTPException(409, "Intent superseded")
        if row["worker"] is not None and row["worker"] != body.worker:
            raise HTTPException(409, "Intent is currently claimed")
        updated = conn.execute(
            """
            UPDATE intents
            SET worker = ?, last_heartbeat_at = ?
            WHERE id = ? AND project_id = ?
              AND to_fact_id IS NULL
              AND superseded_at IS NULL
              AND (worker IS NULL OR worker = ?)
              AND (supersede_requested_at IS NULL OR worker = ?)
            """,
            (body.worker, now, intent_id, project_id, body.worker, body.worker),
        )
        if updated.rowcount != 1:
            if _close_requested_supersede(conn, project_id, intent_id, now):
                raise HTTPException(409, "Intent superseded")
            row = get_intent_or_404(conn, project_id, intent_id)
            if row["to_fact_id"] is not None:
                raise HTTPException(409, "Intent already concluded")
            if row["superseded_at"] is not None:
                raise HTTPException(409, "Intent already superseded")
            raise HTTPException(409, "Intent is currently claimed")
        updated_row = conn.execute(
            "SELECT * FROM intents WHERE id = ? AND project_id = ?",
            (intent_id, project_id),
        ).fetchone()
        return intent_to_model(conn, updated_row, project_id)


@router.post(
    "/projects/{project_id}/intents/{intent_id}/release",
    response_model=Intent,
)
def release(project_id: str, intent_id: str, body: HeartbeatRequest):
    with get_conn() as conn:
        check_project_active(conn, project_id)
        row = get_releasable_open_intent_or_404(conn, project_id, intent_id, body.worker)

        if row["worker"] == body.worker:
            now = utcnow()
            conn.execute(
                """
                UPDATE intents
                SET worker = NULL,
                    superseded_at = CASE
                        WHEN supersede_requested_at IS NOT NULL THEN ?
                        ELSE superseded_at
                    END,
                    superseded_reason = CASE
                        WHEN supersede_requested_at IS NOT NULL THEN supersede_requested_reason
                        ELSE superseded_reason
                    END,
                    review_ledger_revision = CASE
                        WHEN supersede_requested_at IS NOT NULL THEN supersede_requested_revision
                        ELSE review_ledger_revision
                    END
                WHERE id = ? AND project_id = ? AND worker = ?
                  AND to_fact_id IS NULL AND superseded_at IS NULL
                """,
                (now, intent_id, project_id, body.worker),
            )
            row = conn.execute(
                "SELECT * FROM intents WHERE id = ? AND project_id = ?",
                (intent_id, project_id),
            ).fetchone()

        return intent_to_model(conn, row, project_id)


@router.post(
    "/projects/{project_id}/intents/{intent_id}/supersede",
    response_model=Intent,
)
def supersede_intent(project_id: str, intent_id: str, body: SupersedeRequest):
    """停止一张尚未完成的工作单。不写 Fact，也不占用 conclude。"""
    with get_conn() as conn:
        check_project_active(conn, project_id)
        row = get_intent_or_404(conn, project_id, intent_id)
        if row["to_fact_id"] is not None:
            raise HTTPException(409, "Intent already concluded")
        if row["superseded_at"] is not None:
            return intent_to_model(conn, row, project_id)
        if row["worker"] is not None:
            now = utcnow()
            conn.execute(
                """
                UPDATE intents
                SET supersede_requested_at = COALESCE(supersede_requested_at, ?),
                    supersede_requested_reason = COALESCE(supersede_requested_reason, ?),
                    supersede_requested_revision = COALESCE(supersede_requested_revision, ?)
                WHERE id = ? AND project_id = ?
                  AND to_fact_id IS NULL AND superseded_at IS NULL AND worker IS NOT NULL
                """,
                (now, body.reason, body.ledger_revision, intent_id, project_id),
            )
            row = get_intent_or_404(conn, project_id, intent_id)
            return intent_to_model(conn, row, project_id)
        now = utcnow()
        updated = conn.execute(
            """
            UPDATE intents
            SET superseded_at = ?, superseded_reason = ?, review_ledger_revision = ?
            WHERE id = ? AND project_id = ? AND to_fact_id IS NULL AND superseded_at IS NULL AND worker IS NULL
            """,
            (now, body.reason, body.ledger_revision, intent_id, project_id),
        )
        if updated.rowcount != 1:
            row = get_intent_or_404(conn, project_id, intent_id)
            if row["superseded_at"] is not None:
                return intent_to_model(conn, row, project_id)
            if row["worker"] is not None:
                raise HTTPException(409, "Intent is currently claimed")
            raise HTTPException(409, "Intent already concluded")
        row = get_intent_or_404(conn, project_id, intent_id)
        return intent_to_model(conn, row, project_id)


@router.post(
    "/projects/{project_id}/intents/{intent_id}/advice",
    response_model=Intent,
)
def advise_intent(project_id: str, intent_id: str, body: AdviseRequest):
    """在原 Intent 上记录下一次 Explore 要复用还是复测。continue 清掉旧建议。"""
    with get_conn() as conn:
        check_project_active(conn, project_id)
        row = get_intent_or_404(conn, project_id, intent_id)
        if row["to_fact_id"] is not None:
            raise HTTPException(409, "Intent already concluded")
        if row["superseded_at"] is not None:
            raise HTTPException(409, "Intent already superseded")
        if body.advice == "continue":
            advice, note = None, None
        else:
            if not body.note:
                raise HTTPException(400, "reuse and revalidate require a note")
            advice, note = body.advice, body.note
        conn.execute(
            """
            UPDATE intents
            SET review_advice = ?, review_note = ?, review_ledger_revision = ?
            WHERE id = ? AND project_id = ? AND to_fact_id IS NULL AND superseded_at IS NULL
            """,
            (advice, note, body.ledger_revision, intent_id, project_id),
        )
        row = get_intent_or_404(conn, project_id, intent_id)
        return intent_to_model(conn, row, project_id)


@router.post("/projects/{project_id}/review-ledger")
def sync_review_ledger(project_id: str, body: ReviewLedgerRequest):
    """清掉过期的未执行 supersede。Advice 只丢掉调用方判定为相关或无法判断的那些。"""
    with get_conn() as conn:
        check_project_active(conn, project_id)
        cleared = conn.execute(
            """
            UPDATE intents
            SET supersede_requested_at = NULL,
                supersede_requested_reason = NULL,
                supersede_requested_revision = NULL
            WHERE project_id = ? AND superseded_at IS NULL
              AND supersede_requested_revision IS NOT NULL
              AND supersede_requested_revision != ?
            """,
            (project_id, body.ledger_revision),
        ).rowcount
        dropped = 0
        ids = [item for item in body.drop_advice_ids if item]
        if ids:
            marks = ",".join("?" for _ in ids)
            dropped = conn.execute(
                f"""
                UPDATE intents
                SET review_advice = NULL, review_note = NULL
                WHERE project_id = ? AND to_fact_id IS NULL AND superseded_at IS NULL
                  AND review_advice IS NOT NULL
                  AND id IN ({marks})
                """,
                (project_id, *ids),
            ).rowcount
        return {"supersede_cleared": cleared, "advice_dropped": dropped}


@router.post(
    "/projects/{project_id}/intents/{intent_id}/conclude",
    response_model=ConcludeResponse,
)
def conclude(project_id: str, intent_id: str, body: ConcludeRequest):
    with get_conn() as conn:
        check_project_active(conn, project_id)
        get_claimable_open_intent_or_404(conn, project_id, intent_id, body.worker)

        now = utcnow()
        fid = next_fact_id(conn, project_id)

        conn.execute(
            "INSERT INTO facts (id, project_id, description) VALUES (?, ?, ?)",
            (fid, project_id, body.description),
        )
        conn.execute(
            "UPDATE intents SET to_fact_id = ?, worker = ?, last_heartbeat_at = ?, concluded_at = ? WHERE id = ? AND project_id = ?",
            (fid, body.worker, now, now, intent_id, project_id),
        )

        updated = conn.execute(
            "SELECT * FROM intents WHERE id = ? AND project_id = ?",
            (intent_id, project_id),
        ).fetchone()

        return ConcludeResponse(
            fact=Fact(id=fid, description=body.description),
            intent=intent_to_model(conn, updated, project_id),
        )
