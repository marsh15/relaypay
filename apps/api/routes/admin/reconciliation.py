"""Statement imports, reconciliation runs and mismatches."""

import tempfile
import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, File, Form, Header, Query, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import AwareDatetime, BaseModel, Field
from relaypay.contracts import StrictRequest
from relaypay.identity.security import Principal
from relaypay.reconciliation.models import (
    ReconciliationMismatch,
    ReconciliationRun,
    StatementImport,
)
from relaypay.reconciliation.scale import StreamedStatementHasher, import_streamed_statement
from relaypay.reconciliation.service import (
    MAX_STATEMENT_BYTES,
    acknowledge_mismatch,
    import_statement,
    journal_public_ids,
    list_mismatches,
    list_reconciliation_runs,
    manual_import_environment,
    read_mismatch,
    read_reconciliation_run,
    refresh_mismatch_evidence,
    resolve_mismatch,
    retry_reconciliation_run,
)

from apps.api.routes.admin.common import AdminDeps
from apps.api.routes.seller_reconciliation import PREVIEW_ROUTE, build_preview_response


class MismatchNote(StrictRequest):
    note: str = Field(min_length=1, max_length=1000)


class MismatchResolution(StrictRequest):
    note: str = Field(min_length=1, max_length=1000)
    compensating_journal_id: str | None = Field(
        default=None, alias="compensatingJournalId", min_length=1, max_length=64
    )


class StreamedStatementImport(BaseModel):
    """What the streamed statement import answers, on creation and on replay."""

    id: str
    run_id: str = Field(alias="runId")
    run_status: str = Field(alias="runStatus")
    algorithm_version: int = Field(alias="algorithmVersion")
    sha256: str


SPOOL_CHUNK_BYTES = 1024 * 1024


def _mismatch_view(
    item: ReconciliationMismatch, journals: dict[uuid.UUID, str]
) -> dict[str, object]:
    linked = item.compensating_journal_id
    return {
        "id": item.public_id,
        "type": item.mismatch_type,
        "status": item.workflow_status,
        "createdAt": item.created_at.isoformat(),
        "acknowledgementNote": item.acknowledgement_note,
        "resolutionNote": item.resolution_note,
        "resolvedAt": item.resolved_at.isoformat() if item.resolved_at else None,
        "compensatingJournalId": journals.get(linked) if linked else None,
    }


def _reconciliation_run_view(
    run: ReconciliationRun, statement: StatementImport, total_items: int
) -> dict[str, object]:
    # Algorithm 1 runs completed before it stored its counts have none to report.
    uncounted = run.status == "COMPLETED" and run.progress_ordinal < total_items
    return {
        "id": run.public_id,
        "status": run.status,
        "algorithmVersion": run.algorithm_version,
        "statementImportId": statement.public_id,
        "provider": statement.provider,
        "sourceReference": statement.source_reference,
        "sourceFormat": statement.source_format,
        "periodStart": statement.period_start.isoformat(),
        "periodEnd": statement.period_end.isoformat(),
        "itemsProcessed": total_items if uncounted else run.progress_ordinal,
        "itemsTotal": total_items,
        "matchedCount": None if uncounted else run.matched_count,
        "mismatchCount": None if uncounted else run.mismatch_count,
        "errorCode": run.safe_error_code,
        "createdAt": run.created_at.isoformat(),
        "startedAt": run.started_at.isoformat() if run.started_at else None,
        "completedAt": run.completed_at.isoformat() if run.completed_at else None,
    }


def add_routes(router: APIRouter, deps: AdminDeps) -> None:
    PrincipalDep = Annotated[Principal, Depends(deps.principal)]
    session_factory = deps.session_factory
    require_csrf = deps.require_csrf

    @router.post(PREVIEW_ROUTE, include_in_schema=False)
    async def post_reconciliation_preview(
        request: Request,
        principal: PrincipalDep,
        csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
    ) -> JSONResponse:
        await run_in_threadpool(require_csrf, principal, csrf_token)
        return await build_preview_response(request)

    @router.post(
        "/admin/v1/environments/{environment_id}/statement-imports",
        responses={201: {"description": "Statement imported; 200 means it already was"}},
    )
    async def post_statement_import(
        environment_id: str,
        principal: PrincipalDep,
        provider: Annotated[Literal["PAYMENT_PROVIDER"], Form()],
        source_reference: Annotated[
            str, Form(alias="sourceReference", min_length=1, max_length=128)
        ],
        source_format: Annotated[Literal["CSV", "JSON"], Form(alias="sourceFormat")],
        period_start: Annotated[AwareDatetime, Form(alias="periodStart")],
        period_end: Annotated[AwareDatetime, Form(alias="periodEnd")],
        statement: Annotated[UploadFile, File()],
        csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
    ) -> JSONResponse:
        await run_in_threadpool(require_csrf, principal, csrf_token)
        raw_bytes = await statement.read(MAX_STATEMENT_BYTES + 1)

        def load() -> tuple[dict[str, str], bool]:
            with session_factory() as session, session.begin():
                result = import_statement(
                    session,
                    principal=principal,
                    environment_public_id=environment_id,
                    provider=provider,
                    source_reference=source_reference,
                    source_format=source_format,
                    period_start=period_start,
                    period_end=period_end,
                    raw_bytes=raw_bytes,
                )
                return (
                    {
                        "id": result.statement_import.public_id,
                        "runId": result.reconciliation_run.public_id,
                        "runStatus": result.reconciliation_run.status,
                        "sha256": result.statement_import.raw_sha256.hex(),
                    },
                    result.created,
                )

        # The import can wait on an advisory lock, so it must not run on the event loop.
        body, created = await run_in_threadpool(load)
        return JSONResponse(status_code=201 if created else 200, content=body)

    @router.post(
        "/admin/v1/environments/{environment_id}/statement-imports/stream",
        status_code=201,
        responses={
            200: {
                "model": StreamedStatementImport,
                "description": "The same source reference and bytes were already imported",
            },
            201: {"model": StreamedStatementImport, "description": "Statement imported"},
        },
        # The handler reads the raw stream itself, so FastAPI cannot infer the body.
        openapi_extra={
            "requestBody": {
                "required": True,
                "content": {"text/csv": {"schema": {"type": "string", "format": "binary"}}},
            }
        },
    )
    async def post_streamed_statement_import(
        request: Request,
        environment_id: str,
        principal: PrincipalDep,
        source_reference: Annotated[
            str, Query(alias="sourceReference", min_length=1, max_length=128)
        ],
        period_start: Annotated[AwareDatetime, Query(alias="periodStart")],
        period_end: Annotated[AwareDatetime, Query(alias="periodEnd")],
        csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
    ) -> JSONResponse:
        """Import a CSV statement of any size: the body is streamed, never held in memory."""

        def authorize() -> None:
            require_csrf(principal, csrf_token)
            with session_factory() as session, session.begin():
                manual_import_environment(
                    session,
                    principal=principal,
                    environment_public_id=environment_id,
                    source_reference=source_reference,
                )

        # Refuse everything the import would refuse anyway before reading the body: the stream can
        # be up to 512 MiB, so a caller without import authority over this environment must not be
        # able to make the API spool it to disk first. The import repeats these checks.
        await run_in_threadpool(authorize)
        with tempfile.SpooledTemporaryFile(max_size=8 * 1024 * 1024) as spool:
            sink = StreamedStatementHasher(spool)
            pending = bytearray()
            async for block in request.stream():
                pending += block
                if len(pending) >= SPOOL_CHUNK_BYTES:
                    # Hashing and disk writes block, so they run off the event loop.
                    await run_in_threadpool(sink.write, bytes(pending))
                    pending.clear()

            def load() -> tuple[dict[str, object], bool]:
                sink.write(bytes(pending))
                digest = sink.finish()
                with session_factory() as session, session.begin():
                    result = import_streamed_statement(
                        session,
                        principal=principal,
                        environment_public_id=environment_id,
                        provider="PAYMENT_PROVIDER",
                        source_reference=source_reference,
                        period_start=period_start,
                        period_end=period_end,
                        body=spool,
                        sha256=digest,
                    )
                    return (
                        {
                            "id": result.statement_import.public_id,
                            "runId": result.reconciliation_run.public_id,
                            "runStatus": result.reconciliation_run.status,
                            "algorithmVersion": result.reconciliation_run.algorithm_version,
                            "sha256": result.statement_import.raw_sha256.hex(),
                        },
                        result.created,
                    )

            body, created = await run_in_threadpool(load)
        return JSONResponse(status_code=201 if created else 200, content=body)

    @router.get("/admin/v1/environments/{environment_id}/reconciliation-runs")
    def get_reconciliation_runs(
        environment_id: str,
        principal: PrincipalDep,
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
    ) -> list[dict[str, object]]:
        with session_factory() as session, session.begin():
            return [
                _reconciliation_run_view(*row)
                for row in list_reconciliation_runs(
                    session, principal=principal, environment_public_id=environment_id, limit=limit
                )
            ]

    @router.get("/admin/v1/environments/{environment_id}/reconciliation-runs/{run_id}")
    def get_reconciliation_run(
        environment_id: str, run_id: str, principal: PrincipalDep
    ) -> dict[str, object]:
        with session_factory() as session, session.begin():
            return _reconciliation_run_view(
                *read_reconciliation_run(
                    session,
                    principal=principal,
                    environment_public_id=environment_id,
                    run_public_id=run_id,
                )
            )

    @router.post(
        "/admin/v1/environments/{environment_id}/reconciliation-runs/{run_id}/retry",
        status_code=202,
    )
    def post_reconciliation_run_retry(
        environment_id: str,
        run_id: str,
        principal: PrincipalDep,
        csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
    ) -> dict[str, object]:
        require_csrf(principal, csrf_token)
        with session_factory() as session, session.begin():
            return _reconciliation_run_view(
                *retry_reconciliation_run(
                    session,
                    principal=principal,
                    environment_public_id=environment_id,
                    run_public_id=run_id,
                )
            )

    @router.get("/admin/v1/environments/{environment_id}/reconciliation-mismatches")
    def get_reconciliation_mismatches(
        environment_id: str,
        principal: PrincipalDep,
        status: Literal["OPEN", "ACKNOWLEDGED", "RESOLVED"] | None = None,
    ) -> list[dict[str, object]]:
        with session_factory() as session, session.begin():
            items = list_mismatches(
                session,
                principal=principal,
                environment_public_id=environment_id,
                workflow_status=status,
            )
            journals = journal_public_ids(session, items)
            return [_mismatch_view(item, journals) for item in items]

    @router.get("/admin/v1/environments/{environment_id}/reconciliation-mismatches/{mismatch_id}")
    def get_reconciliation_mismatch(
        environment_id: str, mismatch_id: str, principal: PrincipalDep
    ) -> dict[str, object]:
        with session_factory() as session, session.begin():
            item, versions = read_mismatch(
                session,
                principal=principal,
                environment_public_id=environment_id,
                mismatch_public_id=mismatch_id,
            )
            return {
                **_mismatch_view(item, journal_public_ids(session, [item])),
                "evidenceVersions": [
                    {
                        "version": version.version,
                        "sha256": version.evidence_sha256.hex(),
                        "createdAt": version.created_at.isoformat(),
                        "evidence": version.evidence,
                    }
                    for version in versions
                ],
            }

    @router.post(
        "/admin/v1/environments/{environment_id}/reconciliation-mismatches/"
        "{mismatch_id}/acknowledge"
    )
    def post_mismatch_acknowledgement(
        environment_id: str,
        mismatch_id: str,
        payload: MismatchNote,
        principal: PrincipalDep,
        csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
    ) -> dict[str, str]:
        require_csrf(principal, csrf_token)
        with session_factory() as session, session.begin():
            mismatch = acknowledge_mismatch(
                session,
                principal=principal,
                environment_public_id=environment_id,
                mismatch_public_id=mismatch_id,
                note=payload.note,
            )
            return {"id": mismatch.public_id, "status": mismatch.workflow_status}

    @router.post(
        "/admin/v1/environments/{environment_id}/reconciliation-mismatches/{mismatch_id}/resolve"
    )
    def post_mismatch_resolution(
        environment_id: str,
        mismatch_id: str,
        payload: MismatchResolution,
        principal: PrincipalDep,
        csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
    ) -> dict[str, str]:
        require_csrf(principal, csrf_token)
        with session_factory() as session, session.begin():
            mismatch = resolve_mismatch(
                session,
                principal=principal,
                environment_public_id=environment_id,
                mismatch_public_id=mismatch_id,
                note=payload.note,
                compensating_journal_public_id=payload.compensating_journal_id,
            )
            return {"id": mismatch.public_id, "status": mismatch.workflow_status}

    @router.post(
        "/admin/v1/environments/{environment_id}/reconciliation-mismatches/"
        "{mismatch_id}/evidence-versions",
        status_code=201,
    )
    def post_mismatch_evidence_version(
        environment_id: str,
        mismatch_id: str,
        principal: PrincipalDep,
        csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
    ) -> dict[str, object]:
        require_csrf(principal, csrf_token)
        with session_factory() as session, session.begin():
            version = refresh_mismatch_evidence(
                session,
                principal=principal,
                environment_public_id=environment_id,
                mismatch_public_id=mismatch_id,
            )
            return {
                "version": version.version,
                "sha256": version.evidence_sha256.hex(),
                "evidence": version.evidence,
            }
