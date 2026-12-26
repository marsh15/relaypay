from http import HTTPStatus
from typing import Any, cast
from urllib.parse import quote

import httpx

from ...client import AuthenticatedClient, Client
from ...types import Response, UNSET
from ... import errors

from ...models.error_response import ErrorResponse
from ...types import UNSET, Unset
from typing import cast



def _get_kwargs(
    environment_id: str,
    resource: str,
    *,
    limit: int | Unset = 25,
    after: None | str | Unset = UNSET,
    status: None | str | Unset = UNSET,
    merchant_account_id: None | str | Unset = UNSET,
    merchant_reference: None | str | Unset = UNSET,
    authorization: None | str | Unset = UNSET,
    relaypay_session: None | str | Unset = UNSET,

) -> dict[str, Any]:
    headers: dict[str, Any] = {}
    if not isinstance(authorization, Unset):
        headers["Authorization"] = authorization



    cookies = {}
    if relaypay_session is not UNSET:
        cookies["relaypay_session"] = relaypay_session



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
    else:
        json_status = status
    params["status"] = json_status

    json_merchant_account_id: None | str | Unset
    if isinstance(merchant_account_id, Unset):
        json_merchant_account_id = UNSET
    else:
        json_merchant_account_id = merchant_account_id
    params["merchantAccountId"] = json_merchant_account_id

    json_merchant_reference: None | str | Unset
    if isinstance(merchant_reference, Unset):
        json_merchant_reference = UNSET
    else:
        json_merchant_reference = merchant_reference
    params["merchantReference"] = json_merchant_reference


    params = {k: v for k, v in params.items() if v is not UNSET and v is not None}


    _kwargs: dict[str, Any] = {
        "method": "get",
        "url": "/api/admin/v1/environments/{environment_id}/operations/{resource}".format(environment_id=quote(str(environment_id), safe=""),resource=quote(str(resource), safe=""),),
        "params": params,
        "cookies": cookies,
    }


    _kwargs["headers"] = headers
    return _kwargs



def _parse_response(*, client: AuthenticatedClient | Client, response: httpx.Response) -> Any | ErrorResponse | None:
    if response.status_code == 200:
        response_200 = response.json()
        return response_200

    if response.status_code == 422:
        response_422 = ErrorResponse.from_dict(response.json())



        return response_422

    if client.raise_on_unexpected_status:
        raise errors.UnexpectedStatus(response.status_code, response.content)
    else:
        return None


def _build_response(*, client: AuthenticatedClient | Client, response: httpx.Response) -> Response[Any | ErrorResponse]:
    return Response(
        status_code=HTTPStatus(response.status_code),
        content=response.content,
        headers=response.headers,
        parsed=_parse_response(client=client, response=response),
    )


def sync_detailed(
    environment_id: str,
    resource: str,
    *,
    client: AuthenticatedClient | Client,
    limit: int | Unset = 25,
    after: None | str | Unset = UNSET,
    status: None | str | Unset = UNSET,
    merchant_account_id: None | str | Unset = UNSET,
    merchant_reference: None | str | Unset = UNSET,
    authorization: None | str | Unset = UNSET,
    relaypay_session: None | str | Unset = UNSET,

) -> Response[Any | ErrorResponse]:
    """ Get Operations Resource

    Args:
        environment_id (str):
        resource (str):
        limit (int | Unset):  Default: 25.
        after (None | str | Unset):
        status (None | str | Unset):
        merchant_account_id (None | str | Unset):
        merchant_reference (None | str | Unset):
        authorization (None | str | Unset):
        relaypay_session (None | str | Unset):

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        Response[Any | ErrorResponse]
     """


    kwargs = _get_kwargs(
        environment_id=environment_id,
resource=resource,
limit=limit,
after=after,
status=status,
merchant_account_id=merchant_account_id,
merchant_reference=merchant_reference,
authorization=authorization,
relaypay_session=relaypay_session,

    )

    response = client.get_httpx_client().request(
        **kwargs,
    )

    return _build_response(client=client, response=response)

def sync(
    environment_id: str,
    resource: str,
    *,
    client: AuthenticatedClient | Client,
    limit: int | Unset = 25,
    after: None | str | Unset = UNSET,
    status: None | str | Unset = UNSET,
    merchant_account_id: None | str | Unset = UNSET,
    merchant_reference: None | str | Unset = UNSET,
    authorization: None | str | Unset = UNSET,
    relaypay_session: None | str | Unset = UNSET,

) -> Any | ErrorResponse | None:
    """ Get Operations Resource

    Args:
        environment_id (str):
        resource (str):
        limit (int | Unset):  Default: 25.
        after (None | str | Unset):
        status (None | str | Unset):
        merchant_account_id (None | str | Unset):
        merchant_reference (None | str | Unset):
        authorization (None | str | Unset):
        relaypay_session (None | str | Unset):

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        Any | ErrorResponse
     """


    return sync_detailed(
        environment_id=environment_id,
resource=resource,
client=client,
limit=limit,
after=after,
status=status,
merchant_account_id=merchant_account_id,
merchant_reference=merchant_reference,
authorization=authorization,
relaypay_session=relaypay_session,

    ).parsed

async def asyncio_detailed(
    environment_id: str,
    resource: str,
    *,
    client: AuthenticatedClient | Client,
    limit: int | Unset = 25,
    after: None | str | Unset = UNSET,
    status: None | str | Unset = UNSET,
    merchant_account_id: None | str | Unset = UNSET,
    merchant_reference: None | str | Unset = UNSET,
    authorization: None | str | Unset = UNSET,
    relaypay_session: None | str | Unset = UNSET,

) -> Response[Any | ErrorResponse]:
    """ Get Operations Resource

    Args:
        environment_id (str):
        resource (str):
        limit (int | Unset):  Default: 25.
        after (None | str | Unset):
        status (None | str | Unset):
        merchant_account_id (None | str | Unset):
        merchant_reference (None | str | Unset):
        authorization (None | str | Unset):
        relaypay_session (None | str | Unset):

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        Response[Any | ErrorResponse]
     """


    kwargs = _get_kwargs(
        environment_id=environment_id,
resource=resource,
limit=limit,
after=after,
status=status,
merchant_account_id=merchant_account_id,
merchant_reference=merchant_reference,
authorization=authorization,
relaypay_session=relaypay_session,

    )

    response = await client.get_async_httpx_client().request(
        **kwargs
    )

    return _build_response(client=client, response=response)

async def asyncio(
    environment_id: str,
    resource: str,
    *,
    client: AuthenticatedClient | Client,
    limit: int | Unset = 25,
    after: None | str | Unset = UNSET,
    status: None | str | Unset = UNSET,
    merchant_account_id: None | str | Unset = UNSET,
    merchant_reference: None | str | Unset = UNSET,
    authorization: None | str | Unset = UNSET,
    relaypay_session: None | str | Unset = UNSET,

) -> Any | ErrorResponse | None:
    """ Get Operations Resource

    Args:
        environment_id (str):
        resource (str):
        limit (int | Unset):  Default: 25.
        after (None | str | Unset):
        status (None | str | Unset):
        merchant_account_id (None | str | Unset):
        merchant_reference (None | str | Unset):
        authorization (None | str | Unset):
        relaypay_session (None | str | Unset):

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        Any | ErrorResponse
     """


    return (await asyncio_detailed(
        environment_id=environment_id,
resource=resource,
client=client,
limit=limit,
after=after,
status=status,
merchant_account_id=merchant_account_id,
merchant_reference=merchant_reference,
authorization=authorization,
relaypay_session=relaypay_session,

    )).parsed
