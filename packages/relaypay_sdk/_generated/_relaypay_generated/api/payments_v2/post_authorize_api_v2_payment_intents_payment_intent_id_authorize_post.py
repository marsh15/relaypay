from http import HTTPStatus
from typing import Any, cast
from urllib.parse import quote

import httpx

from ...client import AuthenticatedClient, Client
from ...types import Response, UNSET
from ... import errors

from ...models.authorize_command_v2 import AuthorizeCommandV2
from ...models.error_response import ErrorResponse
from ...models.operation_accepted import OperationAccepted
from ...models.operation_result import OperationResult
from ...types import UNSET, Unset
from typing import cast



def _get_kwargs(
    payment_intent_id: str,
    *,
    body: AuthorizeCommandV2,
    authorization: None | str | Unset = UNSET,
    idempotency_key: None | str,

) -> dict[str, Any]:
    headers: dict[str, Any] = {}
    if not isinstance(authorization, Unset):
        headers["Authorization"] = authorization

    headers["Idempotency-Key"] = idempotency_key



    

    

    _kwargs: dict[str, Any] = {
        "method": "post",
        "url": "/api/v2/payment_intents/{payment_intent_id}/authorize".format(payment_intent_id=quote(str(payment_intent_id), safe=""),),
    }

    _kwargs["json"] = body.to_dict()

    headers["Content-Type"] = "application/json"

    _kwargs["headers"] = headers
    return _kwargs



def _parse_response(*, client: AuthenticatedClient | Client, response: httpx.Response) -> ErrorResponse | OperationAccepted | OperationResult | None:
    if response.status_code == 200:
        response_200 = OperationResult.from_dict(response.json())



        return response_200

    if response.status_code == 202:
        response_202 = OperationAccepted.from_dict(response.json())



        return response_202

    if response.status_code == 400:
        response_400 = ErrorResponse.from_dict(response.json())



        return response_400

    if response.status_code == 401:
        response_401 = ErrorResponse.from_dict(response.json())



        return response_401

    if response.status_code == 403:
        response_403 = ErrorResponse.from_dict(response.json())



        return response_403

    if response.status_code == 404:
        response_404 = ErrorResponse.from_dict(response.json())



        return response_404

    if response.status_code == 409:
        response_409 = ErrorResponse.from_dict(response.json())



        return response_409

    if response.status_code == 413:
        response_413 = ErrorResponse.from_dict(response.json())



        return response_413

    if response.status_code == 422:
        response_422 = ErrorResponse.from_dict(response.json())



        return response_422

    if response.status_code == 429:
        response_429 = ErrorResponse.from_dict(response.json())



        return response_429

    if response.status_code == 503:
        response_503 = ErrorResponse.from_dict(response.json())



        return response_503

    if client.raise_on_unexpected_status:
        raise errors.UnexpectedStatus(response.status_code, response.content)
    else:
        return None


def _build_response(*, client: AuthenticatedClient | Client, response: httpx.Response) -> Response[ErrorResponse | OperationAccepted | OperationResult]:
    return Response(
        status_code=HTTPStatus(response.status_code),
        content=response.content,
        headers=response.headers,
        parsed=_parse_response(client=client, response=response),
    )


def sync_detailed(
    payment_intent_id: str,
    *,
    client: AuthenticatedClient | Client,
    body: AuthorizeCommandV2,
    authorization: None | str | Unset = UNSET,
    idempotency_key: None | str,

) -> Response[ErrorResponse | OperationAccepted | OperationResult]:
    """ Post Authorize

    Args:
        payment_intent_id (str):
        authorization (None | str | Unset):
        idempotency_key (None | str):
        body (AuthorizeCommandV2): /api/v2 authorize: optionally hold funds for a custom period
            (default AUTH_HOLD_SECONDS).

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        Response[ErrorResponse | OperationAccepted | OperationResult]
     """


    kwargs = _get_kwargs(
        payment_intent_id=payment_intent_id,
body=body,
authorization=authorization,
idempotency_key=idempotency_key,

    )

    response = client.get_httpx_client().request(
        **kwargs,
    )

    return _build_response(client=client, response=response)

def sync(
    payment_intent_id: str,
    *,
    client: AuthenticatedClient | Client,
    body: AuthorizeCommandV2,
    authorization: None | str | Unset = UNSET,
    idempotency_key: None | str,

) -> ErrorResponse | OperationAccepted | OperationResult | None:
    """ Post Authorize

    Args:
        payment_intent_id (str):
        authorization (None | str | Unset):
        idempotency_key (None | str):
        body (AuthorizeCommandV2): /api/v2 authorize: optionally hold funds for a custom period
            (default AUTH_HOLD_SECONDS).

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        ErrorResponse | OperationAccepted | OperationResult
     """


    return sync_detailed(
        payment_intent_id=payment_intent_id,
client=client,
body=body,
authorization=authorization,
idempotency_key=idempotency_key,

    ).parsed

async def asyncio_detailed(
    payment_intent_id: str,
    *,
    client: AuthenticatedClient | Client,
    body: AuthorizeCommandV2,
    authorization: None | str | Unset = UNSET,
    idempotency_key: None | str,

) -> Response[ErrorResponse | OperationAccepted | OperationResult]:
    """ Post Authorize

    Args:
        payment_intent_id (str):
        authorization (None | str | Unset):
        idempotency_key (None | str):
        body (AuthorizeCommandV2): /api/v2 authorize: optionally hold funds for a custom period
            (default AUTH_HOLD_SECONDS).

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        Response[ErrorResponse | OperationAccepted | OperationResult]
     """


    kwargs = _get_kwargs(
        payment_intent_id=payment_intent_id,
body=body,
authorization=authorization,
idempotency_key=idempotency_key,

    )

    response = await client.get_async_httpx_client().request(
        **kwargs
    )

    return _build_response(client=client, response=response)

async def asyncio(
    payment_intent_id: str,
    *,
    client: AuthenticatedClient | Client,
    body: AuthorizeCommandV2,
    authorization: None | str | Unset = UNSET,
    idempotency_key: None | str,

) -> ErrorResponse | OperationAccepted | OperationResult | None:
    """ Post Authorize

    Args:
        payment_intent_id (str):
        authorization (None | str | Unset):
        idempotency_key (None | str):
        body (AuthorizeCommandV2): /api/v2 authorize: optionally hold funds for a custom period
            (default AUTH_HOLD_SECONDS).

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        ErrorResponse | OperationAccepted | OperationResult
     """


    return (await asyncio_detailed(
        payment_intent_id=payment_intent_id,
client=client,
body=body,
authorization=authorization,
idempotency_key=idempotency_key,

    )).parsed
