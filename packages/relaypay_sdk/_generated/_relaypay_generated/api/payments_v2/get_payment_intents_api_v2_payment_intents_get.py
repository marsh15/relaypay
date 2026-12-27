from http import HTTPStatus
from typing import Any, cast
from urllib.parse import quote

import httpx

from ...client import AuthenticatedClient, Client
from ...types import Response, UNSET
from ... import errors

from ...models.error_response import ErrorResponse
from ...models.get_payment_intents_api_v2_payment_intents_get_status_type_0 import GetPaymentIntentsApiV2PaymentIntentsGetStatusType0
from ...models.payment_intent_page_v2 import PaymentIntentPageV2
from ...types import UNSET, Unset
from typing import cast



def _get_kwargs(
    *,
    limit: int | Unset = 25,
    after: None | str | Unset = UNSET,
    status: GetPaymentIntentsApiV2PaymentIntentsGetStatusType0 | None | Unset = UNSET,
    merchant_reference: None | str | Unset = UNSET,
    authorization: None | str | Unset = UNSET,

) -> dict[str, Any]:
    headers: dict[str, Any] = {}
    if not isinstance(authorization, Unset):
        headers["Authorization"] = authorization



    

    params: dict[str, Any] = {}

    params["limit"] = limit

    json_after: None | str | Unset
    if isinstance(after, Unset):
        json_after = UNSET
    else:
        json_after = after
    params["after"] = json_after

    json_status: None | str | Unset
    if isinstance(status, Unset):
        json_status = UNSET
    elif isinstance(status, GetPaymentIntentsApiV2PaymentIntentsGetStatusType0):
        json_status = status.value
    else:
        json_status = status
    params["status"] = json_status

    json_merchant_reference: None | str | Unset
    if isinstance(merchant_reference, Unset):
        json_merchant_reference = UNSET
    else:
        json_merchant_reference = merchant_reference
    params["merchantReference"] = json_merchant_reference


    params = {k: v for k, v in params.items() if v is not UNSET and v is not None}


    _kwargs: dict[str, Any] = {
        "method": "get",
        "url": "/api/v2/payment_intents",
        "params": params,
    }


    _kwargs["headers"] = headers
    return _kwargs



def _parse_response(*, client: AuthenticatedClient | Client, response: httpx.Response) -> ErrorResponse | PaymentIntentPageV2 | None:
    if response.status_code == 200:
        response_200 = PaymentIntentPageV2.from_dict(response.json())



        return response_200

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

    if response.status_code == 422:
        response_422 = ErrorResponse.from_dict(response.json())



        return response_422

    if response.status_code == 429:
        response_429 = ErrorResponse.from_dict(response.json())



        return response_429

    if client.raise_on_unexpected_status:
        raise errors.UnexpectedStatus(response.status_code, response.content)
    else:
        return None


def _build_response(*, client: AuthenticatedClient | Client, response: httpx.Response) -> Response[ErrorResponse | PaymentIntentPageV2]:
    return Response(
        status_code=HTTPStatus(response.status_code),
        content=response.content,
        headers=response.headers,
        parsed=_parse_response(client=client, response=response),
    )


def sync_detailed(
    *,
    client: AuthenticatedClient | Client,
    limit: int | Unset = 25,
    after: None | str | Unset = UNSET,
    status: GetPaymentIntentsApiV2PaymentIntentsGetStatusType0 | None | Unset = UNSET,
    merchant_reference: None | str | Unset = UNSET,
    authorization: None | str | Unset = UNSET,

) -> Response[ErrorResponse | PaymentIntentPageV2]:
    """ Get Payment Intents

    Args:
        limit (int | Unset):  Default: 25.
        after (None | str | Unset):
        status (GetPaymentIntentsApiV2PaymentIntentsGetStatusType0 | None | Unset):
        merchant_reference (None | str | Unset):
        authorization (None | str | Unset):

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        Response[ErrorResponse | PaymentIntentPageV2]
     """


    kwargs = _get_kwargs(
        limit=limit,
after=after,
status=status,
merchant_reference=merchant_reference,
authorization=authorization,

    )

    response = client.get_httpx_client().request(
        **kwargs,
    )

    return _build_response(client=client, response=response)

def sync(
    *,
    client: AuthenticatedClient | Client,
    limit: int | Unset = 25,
    after: None | str | Unset = UNSET,
    status: GetPaymentIntentsApiV2PaymentIntentsGetStatusType0 | None | Unset = UNSET,
    merchant_reference: None | str | Unset = UNSET,
    authorization: None | str | Unset = UNSET,

) -> ErrorResponse | PaymentIntentPageV2 | None:
    """ Get Payment Intents

    Args:
        limit (int | Unset):  Default: 25.
        after (None | str | Unset):
        status (GetPaymentIntentsApiV2PaymentIntentsGetStatusType0 | None | Unset):
        merchant_reference (None | str | Unset):
        authorization (None | str | Unset):

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        ErrorResponse | PaymentIntentPageV2
     """


    return sync_detailed(
        client=client,
limit=limit,
after=after,
status=status,
merchant_reference=merchant_reference,
authorization=authorization,

    ).parsed

async def asyncio_detailed(
    *,
    client: AuthenticatedClient | Client,
    limit: int | Unset = 25,
    after: None | str | Unset = UNSET,
    status: GetPaymentIntentsApiV2PaymentIntentsGetStatusType0 | None | Unset = UNSET,
    merchant_reference: None | str | Unset = UNSET,
    authorization: None | str | Unset = UNSET,

) -> Response[ErrorResponse | PaymentIntentPageV2]:
    """ Get Payment Intents

    Args:
        limit (int | Unset):  Default: 25.
        after (None | str | Unset):
        status (GetPaymentIntentsApiV2PaymentIntentsGetStatusType0 | None | Unset):
        merchant_reference (None | str | Unset):
        authorization (None | str | Unset):

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        Response[ErrorResponse | PaymentIntentPageV2]
     """


    kwargs = _get_kwargs(
        limit=limit,
after=after,
status=status,
merchant_reference=merchant_reference,
authorization=authorization,

    )

    response = await client.get_async_httpx_client().request(
        **kwargs
    )

    return _build_response(client=client, response=response)

async def asyncio(
    *,
    client: AuthenticatedClient | Client,
    limit: int | Unset = 25,
    after: None | str | Unset = UNSET,
    status: GetPaymentIntentsApiV2PaymentIntentsGetStatusType0 | None | Unset = UNSET,
    merchant_reference: None | str | Unset = UNSET,
    authorization: None | str | Unset = UNSET,

) -> ErrorResponse | PaymentIntentPageV2 | None:
    """ Get Payment Intents

    Args:
        limit (int | Unset):  Default: 25.
        after (None | str | Unset):
        status (GetPaymentIntentsApiV2PaymentIntentsGetStatusType0 | None | Unset):
        merchant_reference (None | str | Unset):
        authorization (None | str | Unset):

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        ErrorResponse | PaymentIntentPageV2
     """


    return (await asyncio_detailed(
        client=client,
limit=limit,
after=after,
status=status,
merchant_reference=merchant_reference,
authorization=authorization,

    )).parsed
