"""What the merchant routes declare in the OpenAPI contract, so that generated clients are typed."""

from typing import Any

from relaypay.contracts import ErrorResponse, OperationAccepted, OperationResult

type Responses = dict[int | str, dict[str, Any]]


def errors(*statuses: int) -> Responses:
    return {status: {"model": ErrorResponse} for status in statuses}


READ_ERRORS = errors(400, 401, 403, 404, 429)
WRITE_ERRORS = errors(400, 401, 403, 404, 409, 413, 429, 503)
# 200 with the final outcome of a command, or 202 while the provider has not decided.
OUTCOME: Responses = {200: {"model": OperationResult}, 202: {"model": OperationAccepted}}
COMMAND: Responses = {**OUTCOME, **WRITE_ERRORS}
