import io
import sqlite3
from contextlib import closing

from fastapi import Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from python_multipart.exceptions import MultipartParseError
from relaypay.errors import RelayPayError
from relaypay_reconcile import ingest, matching, report
from relaypay_reconcile.errors import ReconcileInputError
from relaypay_reconcile.mapping import MAX_MAPPING_BYTES, mapping_from_bytes
from starlette.datastructures import FormData, UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser

PREVIEW_ROUTE = "/admin/v1/reconcile/preview"
PREVIEW_PATH = f"/api{PREVIEW_ROUTE}"
MAX_UPLOAD_BYTES = 5 * 1024 * 1024
MAX_PREVIEW_BODY_BYTES = MAX_UPLOAD_BYTES + 64 * 1024
MAX_ROWS_PER_FILE = 50_000
MAX_PREVIEW_FINDINGS = 100


class _InMemoryMultipartParser(MultiPartParser):
    # The ASGI body cap is no greater than this threshold, so file parts stay in memory.
    spool_max_size = MAX_PREVIEW_BODY_BYTES


def _invalid(message: str) -> RelayPayError:
    return RelayPayError(code="INVALID_RECONCILIATION_INPUT", message=message, http_status=422)


async def build_preview_response(request: Request) -> JSONResponse:
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != (
        "multipart/form-data"
    ):
        raise _invalid("Upload settlement and orders CSV files as multipart form data")
    parser = _InMemoryMultipartParser(
        request.headers, request.stream(), max_files=3, max_fields=1, max_part_size=128
    )
    try:
        form = await parser.parse()
    except (MultiPartException, MultipartParseError) as error:
        raise _invalid("The multipart upload is invalid") from error
    try:
        result = await run_in_threadpool(_preview, form)
    except ReconcileInputError as error:
        raise _invalid(str(error)[:500]) from error
    finally:
        await form.close()
    return JSONResponse(result)


def _preview(form: FormData) -> dict[str, object]:
    allowed = {"settlement", "orders", "mapping", "format"}
    if not set(form) <= allowed or len(form.multi_items()) != len(form):
        raise _invalid("Submit each upload field at most once and use only the supported fields")
    settlement_file = form.get("settlement")
    orders_file = form.get("orders")
    mapping_file = form.get("mapping")
    format_name = form.get("format")
    if not isinstance(settlement_file, UploadFile) or not isinstance(orders_file, UploadFile):
        raise _invalid("Both the settlement CSV and the orders CSV are required")
    if mapping_file is not None and not isinstance(mapping_file, UploadFile):
        raise _invalid("The mapping must be a JSON file")
    if format_name is not None and not isinstance(format_name, str):
        raise _invalid("The format must be a preset name")
    total_size = sum(
        upload.size or 0 for upload in (settlement_file, orders_file, mapping_file) if upload
    )
    if total_size > MAX_UPLOAD_BYTES:
        raise RelayPayError(
            code="REQUEST_BODY_TOO_LARGE",
            message="The combined file size exceeds 5 MiB",
            http_status=413,
            details={"maxBytes": MAX_UPLOAD_BYTES},
        )
    mapping_bytes = mapping_file.file.read(MAX_MAPPING_BYTES + 1) if mapping_file else None
    mapping = mapping_from_bytes(mapping_bytes, format_name)

    with closing(sqlite3.connect(":memory:", isolation_level=None)) as conn:
        conn.execute("PRAGMA temp_store = MEMORY")
        ingest.create_tables(conn)
        conn.execute("BEGIN")
        with (
            io.TextIOWrapper(settlement_file.file, encoding="utf-8-sig", newline="") as settlement,
            io.TextIOWrapper(orders_file.file, encoding="utf-8-sig", newline="") as orders,
        ):
            settlement_counts = ingest.load_rows(
                settlement,
                conn,
                "settlement CSV",
                mapping.settlement,
                mapping,
                ingest.INSERT_SETTLEMENT,
                max_rows=MAX_ROWS_PER_FILE,
            )
            order_counts = ingest.load_rows(
                orders,
                conn,
                "orders CSV",
                mapping.orders,
                mapping,
                ingest.INSERT_ORDERS,
                max_rows=MAX_ROWS_PER_FILE,
            )
        conn.execute("COMMIT")
        matching.reconcile(conn, mapping)
        summary = report.summarize(conn, settlement_counts, order_counts, mapping)
        findings = [
            {
                "exception": exception,
                "kind": kind,
                "reference": reference,
                "side": side,
                "expected_paise": str(expected) if expected is not None else None,
                "actual_paise": str(actual) if actual is not None else None,
                "detail": detail,
            }
            for exception, kind, reference, side, expected, actual, _, detail in (
                report.findings_cursor(conn, limit=MAX_PREVIEW_FINDINGS)
            )
        ]
    return {
        "settlement": summary.settlement._asdict(),
        "orders": summary.orders._asdict(),
        "counts": {kind.name: count for kind, count in summary.counts.items()},
        "total": summary.total,
        "coverage": summary.coverage,
        "findings": findings,
    }
