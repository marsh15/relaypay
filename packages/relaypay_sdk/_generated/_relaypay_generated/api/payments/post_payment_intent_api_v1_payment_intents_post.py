from http import HTTPStatus
from typing import Any, cast
from urllib.parse import quote

import httpx

from ...client import AuthenticatedClient, Client
from ...types import Response, UNSET
from ... import errors

from ...models.created_payment_intent import CreatedPaymentIntent
from ...models.error_response import ErrorResponse
from ...models.payment_intent_create import PaymentIntentCreate
from ...types import UNSET, Unset
from typing import cast



def _get_kwargs(
    *,
    body: PaymentIntentCreate,
    authorization: None | str | Unset = UNSET,
    idempotency_key: None | str,

) -> dict[str, Any]:
    headers: dict[str, Any] = {}
    if not isinstance(authorization, Unset):
        headers["Authorization"] = authorization

    headers["Idempotency-Key"] = idempotency_key



    

    

    _kwargs: dict[str, Any] = {
        "method": "post",
        "url": "/api/v1/payment_intents",
    }

    _kwargs["json"] = body.to_dict()

    headers["Content-Type"] = "application/json"

    _kwargs["headers"] = headers
    return _kwargs



def _parse_response(*, client: AuthenticatedClient | Client, response: httpx.Response) -> CreatedPaymentIntent | ErrorResponse | None:
    if response.status_code == 201:
        response_201 = CreatedPaymentIntent.from_dict(response.json())



        return response_201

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


def _build_response(*, client: AuthenticatedClient | Client, response: httpx.Response) -> Response[CreatedPaymentIntent | ErrorResponse]:
    return Response(
        status_code=HTTPStatus(response.status_code),
        content=response.content,
        headers=response.headers,
        parsed=_parse_response(client=client, response=response),
    )


def sync_detailed(
    *,
    client: AuthenticatedClient | Client,
    body: PaymentIntentCreate,
    authorization: None | str | Unset = UNSET,
    idempotency_key: None | str,

) -> Response[CreatedPaymentIntent | ErrorResponse]:
    """ Post Payment Intent

    Args:
        authorization (None | str | Unset):
        idempotency_key (None | str):
        body (PaymentIntentCreate):

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        Response[CreatedPaymentIntent | ErrorResponse]
     """


    kwargs = _get_kwargs(
        body=body,
authorization=authorization,
idempotency_key=idempotency_key,

    )

    response = client.get_httpx_client().request(
        **kwargs,
    )

    return _build_response(client=client, response=response)

def sync(
    *,
    client: AuthenticatedClient | Client,
    body: PaymentIntentCreate,
    authorization: None | str | Unset = UNSET,
    idempotency_key: None | str,

) -> CreatedPaymentIntent | ErrorResponse | None:
    """ Post Payment Intent

    Args:
        authorization (None | str | Unset):
        idempotency_key (None | str):
        body (PaymentIntentCreate):

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        CreatedPaymentIntent | ErrorResponse
     """


    return sync_detailed(
        client=client,
body=body,
authorization=authorization,
idempotency_key=idempotency_key,

    ).parsed

async def asyncio_detailed(
    *,
    client: AuthenticatedClient | Client,
    body: PaymentIntentCreate,
    authorization: None | str | Unset = UNSET,
    idempotency_key: None | str,

) -> Response[CreatedPaymentIntent | ErrorResponse]:
    """ Post Payment Intent

    Args:
        authorization (None | str | Unset):
        idempotency_key (None | str):
        body (PaymentIntentCreate):

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        Response[CreatedPaymentIntent | ErrorResponse]
     """


    kwargs = _get_kwargs(
        body=body,
authorization=authorization,
idempotency_key=idempotency_key,

    )

    response = await client.get_async_httpx_client().request(
        **kwargs
    )

    return _build_response(client=client, response=response)

async def asyncio(
    *,
    client: AuthenticatedClient | Client,
    body: PaymentIntentCreate,
    authorization: None | str | Unset = UNSET,
    idempotency_key: None | str,

) -> CreatedPaymentIntent | ErrorResponse | None:
    """ Post Payment Intent

    Args:
        authorization (None | str | Unset):
        idempotency_key (None | str):
        body (PaymentIntentCreate):

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        CreatedPaymentIntent | ErrorResponse
     """


    return (await asyncio_detailed(
        client=client,
body=body,
authorization=authorization,
idempotency_key=idempotency_key,

    )).parsed
