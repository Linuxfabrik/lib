#! /usr/bin/env python3
# -*- coding: utf-8; py-indent-offset: 4 -*-
#
# Author:  Linuxfabrik GmbH, Zurich, Switzerland
# Contact: info (at) linuxfabrik (dot) ch
#          https://www.linuxfabrik.ch/
# License: The Unlicense, see LICENSE file.

# https://github.com/Linuxfabrik/lib/blob/main/CONTRIBUTING.md

"""Provides functions using the Infomanik REST-API."""

__author__ = 'Linuxfabrik GmbH, Zurich/Switzerland'
__version__ = '2026121801'

import contextlib
import hashlib
import json

from . import cache, db_sqlite, time, url

try:
    import fcntl
except ImportError:
    # Windows: no advisory file locks, the cache works without them
    fcntl = None

BASE_URL = 'https://api.infomaniak.com'
CACHE_FILENAME = 'linuxfabrik-monitoring-plugins-infomaniak.db'


def get_events(token, insecure=False, no_proxy=False, proxy=None, timeout=8):
    """
    Get all Infomaniak Events.

    This function queries the Infomaniak API to retrieve all available events. Requires an
    OAuth Bearer token for authentication.

    Parameters
    ----------
    token : str
        OAuth2 Bearer token used for authentication.
    insecure : bool, optional
        Disable SSL verification. Default is `False`.
    no_proxy : bool, optional
        Ignore proxy settings. Default is `False`.
    proxy : str, optional
        Proxy to reach the target through, overriding the one the environment names.
        Defaults to `None`, which leaves the choice to the environment.
    timeout : int, optional
        Timeout for the request in seconds. Default is 8.

    Returns
    -------
    tuple (bool, dict or str)
        - If successful, returns `(True, events dictionary)`.
        - If failed, returns `(False, error message)`.

    Notes
    -----
    - API documentation: https://developer.infomaniak.com/docs/api/get/2/events

    Examples
    --------
    >>> success, events = get_events(token)
    >>> if success:
    ...     print(events)
    """
    uri = f'{BASE_URL}/2/events?locale=en'
    headers = {'Authorization': f'Bearer {token}'}
    success, events = url.fetch_json(
        uri,
        header=headers,
        insecure=insecure,
        no_proxy=no_proxy,
        proxy=proxy,
        timeout=timeout,
    )

    if not success:
        return success, events
    if not events:
        return False, f'There was no result from {uri}.'
    if events.get('result') != 'success':
        return False, events.get('error', {}).get('description', 'Unknown error')

    return True, events


@contextlib.contextmanager
def _fetch_lock():
    """
    Let one process at a time ask the API for a resource that is not in the cache.

    Checks that start at the same moment would otherwise all find the cache empty and
    send the same requests in the same order: every run burns its share of the API rate
    limit on answers the others fetch as well, and none of them gets through. With the
    lock the first one fetches, the others wait and read its answer from the cache.

    The lock is an advisory `flock()` on a file next to the cache database and is
    released by the kernel when the process ends, so a killed check cannot leave it
    behind. Without `fcntl` (Windows), or if the lock file cannot be opened, the
    caller simply proceeds without a lock.
    """
    handle = None
    if fcntl is not None:
        success, lock_path = db_sqlite.get_db_path(filename=f'{CACHE_FILENAME}.lock')
        if success:
            try:
                handle = open(lock_path, 'a')  # noqa: SIM115 held until the fetch ends
                fcntl.flock(handle, fcntl.LOCK_EX)
            except OSError:
                pass
    try:
        yield
    finally:
        if handle is not None:
            handle.close()


def _get_cached(cache_key):
    """Return the cached API answer for `cache_key`, or `None` if there is no usable one."""
    cached = cache.get(cache_key, filename=CACHE_FILENAME)
    if not cached:
        return None
    try:
        return json.loads(cached)
    except (TypeError, ValueError):
        return None


def _fetch_json(
    uri,
    token,
    cache_expire=0,
    insecure=False,
    no_proxy=False,
    proxy=None,
    timeout=8,
):
    """
    Fetch one Infomaniak API resource, optionally through the local cache.

    Every resource is cached on its own, so callers that run at the same time and get
    rate limited halfway (HTTP 429) still leave the answers they got for each other. On
    the next run only the missing resources are fetched.

    Parameters
    ----------
    uri : str
        Full URL of the API resource.
    token : str
        OAuth2 Bearer token used for authentication.
    cache_expire : int, optional
        Minutes a successful answer is served from the local cache. `0` (default)
        disables the cache.
    insecure : bool, optional
        Disable SSL verification. Default is `False`.
    no_proxy : bool, optional
        Ignore proxy settings. Default is `False`.
    proxy : str, optional
        Proxy to reach the target through, overriding the one the environment names.
        Defaults to `None`, which leaves the choice to the environment.
    timeout : int, optional
        Timeout for the request in seconds. Default is 8.

    Returns
    -------
    tuple (bool, dict or str)
        Whatever `url.fetch_json()` returns, or `(True, cached answer)`.

    Notes
    -----
    - Only answers with `result == 'success'` are cached.
    - With the cache enabled, only one process at a time fetches a missing resource, see
      `_fetch_lock()`.
    - The cache key carries a hash of the token, so one token is never answered with
      what another token was allowed to see.
    """
    fetch_kwargs = {
        'header': {'Authorization': f'Bearer {token}'},
        'insecure': insecure,
        'no_proxy': no_proxy,
        'proxy': proxy,
        'timeout': timeout,
    }
    if not cache_expire:
        return url.fetch_json(uri, **fetch_kwargs)

    token_hash = hashlib.sha256(token.encode()).hexdigest()
    cache_key = f'{uri}:{token_hash}'

    cached = _get_cached(cache_key)
    if cached is not None:
        return True, cached

    with _fetch_lock():
        # another process may have fetched it while this one waited for the lock
        cached = _get_cached(cache_key)
        if cached is not None:
            return True, cached

        success, result = url.fetch_json(uri, **fetch_kwargs)
        if success and isinstance(result, dict) and result.get('result') == 'success':
            cache.set(
                cache_key,
                json.dumps(result),
                time.now() + cache_expire * 60,
                filename=CACHE_FILENAME,
            )

    return success, result


def get_swiss_backup_products(
    account_id,
    token,
    insecure=False,
    no_proxy=False,
    proxy=None,
    timeout=8,
    cache_expire=0,
):
    """
    Get all Infomaniak Swiss Backup products.

    This function queries the Infomaniak API to retrieve all Swiss Backup products for a given
    account ID. Requires an OAuth Bearer token for authentication.

    Parameters
    ----------
    account_id : str
        ID of the Infomaniak account.
    token : str
        OAuth2 Bearer token used for authentication.
    insecure : bool, optional
        Disable SSL verification. Default is `False`.
    no_proxy : bool, optional
        Ignore proxy settings. Default is `False`.
    proxy : str, optional
        Proxy to reach the target through, overriding the one the environment names.
        Defaults to `None`, which leaves the choice to the environment.
    timeout : int, optional
        Timeout for the request in seconds. Default is 8.
    cache_expire : int, optional
        Minutes a successful API answer is served from the local cache. `0` (default)
        disables the cache.

    Returns
    -------
    tuple (bool, dict or str)
        - If successful, returns `(True, products dictionary)`.
        - If failed, returns `(False, error message)`.

    Notes
    -----
    - API documentation: https://developer.infomaniak.com/docs/api/get/1/swiss_backups

    Examples
    --------
    >>> success, products = get_swiss_backup_products(account_id, token)
    >>> if success:
    ...     print(products)
    """
    uri = f'{BASE_URL}/1/swiss_backups?account_id={account_id}'
    success, products = _fetch_json(
        uri,
        token,
        cache_expire=cache_expire,
        insecure=insecure,
        no_proxy=no_proxy,
        proxy=proxy,
        timeout=timeout,
    )

    if not success:
        return success, products
    if not products:
        return False, f'There was no result from {uri}.'
    if products.get('result') != 'success':
        return False, products.get('error', {}).get('description', 'Unknown error')

    return True, products


def get_swiss_backup_slots(
    account_id,
    token,
    insecure=False,
    no_proxy=False,
    proxy=None,
    timeout=8,
    cache_expire=0,
):
    """
    Get all devices/slots for each Infomaniak Swiss Backup product.

    This function retrieves all devices (slots) for every Swiss Backup product under a specific
    Infomaniak account.

    Parameters
    ----------
    account_id : str
        ID of the Infomaniak account.
    token : str
        OAuth2 Bearer token used for authentication.
    insecure : bool, optional
        Disable SSL verification. Default is `False`.
    no_proxy : bool, optional
        Ignore proxy settings. Default is `False`.
    proxy : str, optional
        Proxy to reach the target through, overriding the one the environment names.
        Defaults to `None`, which leaves the choice to the environment.
    timeout : int, optional
        Timeout for the request in seconds. Default is 8.
    cache_expire : int, optional
        Minutes a successful API answer is served from the local cache. `0` (default)
        disables the cache.

    Returns
    -------
    tuple (bool, list or str)
        - If successful, returns `(True, list of slots with additional info)`.
        - If failed, returns `(False, error message)`.

    Notes
    -----
    - API documentation:
      https://developer.infomaniak.com/docs/api/get/1/swiss_backups/{swiss_backup_id}/slots/{slot_id}

    Examples
    --------
    >>> success, slots = get_swiss_backup_slots(account_id, token)
    >>> if success:
    ...     print(slots)
    """
    success, products = get_swiss_backup_products(
        account_id,
        token,
        insecure=insecure,
        no_proxy=no_proxy,
        proxy=proxy,
        timeout=timeout,
        cache_expire=cache_expire,
    )
    if not success:
        return success, products

    slots = []
    for product in products.get('data', []):
        uri = f'{BASE_URL}/1/swiss_backups/{product.get("id")}/slots'
        success, slot = _fetch_json(
            uri,
            token,
            cache_expire=cache_expire,
            insecure=insecure,
            no_proxy=no_proxy,
            proxy=proxy,
            timeout=timeout,
        )
        if not success:
            return success, slot
        if not slot:
            return False, f'There was no result from {uri}.'
        if slot.get('result') != 'success':
            return False, slot.get('error', {}).get('description', 'Unknown error')

        slot['product_customer_name'] = product.get('customer_name')
        slot['product_tags'] = product.get('tags')
        slots.append(slot)

    return True, slots
