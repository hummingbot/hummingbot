"""The Solana RPC every read, simulation and send of the transaction module goes to.

The URL may carry the provider's key in its path, so nothing here puts it in an
error or a log line: errors name the method and what the node said, and the log
names only the host.

A call site that reads public data (a pool, a mint, a program's accounts) may
share its read for a TTL it gives (``Rpc.call(..., shared=ttl_s)``): one read a
key per TTL in this process. Only the read-only methods of :data:`SHAREABLE` may
be shared; a call that does not say ``shared`` reads the chain, and inside
:func:`fresh_reads` (a build, a simulation) every call does.
"""

from __future__ import annotations

import asyncio
import contextvars
import functools
import hashlib
import json
import logging
import time
from contextlib import contextmanager
from typing import Any, Awaitable, Callable, Iterator, Optional, ParamSpec, TypeVar
from urllib.parse import urlsplit

import aiohttp

P = ParamSpec("P")
T = TypeVar("T")

TIMEOUT_S = 20.0

log = logging.getLogger(__name__)


class RpcError(RuntimeError):
    """The RPC refused a call or could not be reached. ``error`` is the RPC's
    own JSON-RPC error object when it answered one."""

    def __init__(
        self,
        method: str,
        message: str,
        error: Optional[dict] = None,
        *,
        rate_limited: bool = False,
    ):
        super().__init__(f"{method}: {message}")
        self.method = method
        self.error = error
        #: The node refused it for its request rate (HTTP 429, or
        #: :data:`RATE_LIMIT_CODES`): asking again later can succeed.
        self.rate_limited = rate_limited


class LaneBusy(Exception):
    """SEC-041.3: the writes' lane is booked past :data:`MAX_BACKLOG_S`
    (:meth:`RpcLimit.reserve`); :func:`take_turn` answers it as
    :class:`RpcBusy`."""


class RpcBusy(RpcError):
    """SEC-041.3: the writes' lane is booked past :data:`MAX_BACKLOG_S`; a
    call of :func:`refused_when_busy` is refused at once, rate-limited (ask
    later)."""

    def __init__(self, method: str):
        super().__init__(
            method,
            "the Solana RPC is busy with other calls; try again in a few seconds",
            rate_limited=True,
        )


def host_of(url: str) -> str:
    """``host[:port]`` of a URL: what may be shown. Never its path or query,
    which is where a provider's key lives."""
    parts = urlsplit(url)
    return parts.netloc.rsplit("@", 1)[-1] if parts.netloc else "<invalid RPC URL>"


#: The most calls one batch request carries.
BATCH_MAX = 50
#: Calls sent alone, never in a batch: a ``getProgramAccounts`` scan can take
#: most of :data:`TIMEOUT_S` and would time out every call batched with it, and
#: a send is never retried (:data:`WRITES`), so no read shares its request.
UNBATCHED = frozenset({"getProgramAccounts", "sendTransaction"})
#: Calls that change the chain: never sent twice.
WRITES = frozenset({"sendTransaction"})
#: Calls that take the writes' lane of the rate limit (INV-984): a send and a
#: simulation. Every call made inside :func:`fresh_reads` (a build, a
#: simulation, a signing check) takes it too.
PRIORITY = WRITES | {"simulateTransaction"}
#: The share of ``agents_hub.rpc.requests_per_second`` kept for the priority
#: calls (INV-984): no backlog of reads delays a send past it. SEC-041.3: the
#: sends' lane (:data:`SEND_SHARE`) is cut from it, the writes' lane
#: (simulations, builds, previews) is the rest.
WRITE_SHARE = 0.25
#: The share kept for sends alone (SEC-041.3): no burst of previews or
#: simulations delays a send past it.
SEND_SHARE = 0.1
#: How far ahead the writes' lane may be booked, in seconds, before a call
#: made inside :func:`refused_when_busy` (a sign preview's) is refused
#: (:class:`RpcBusy`, SEC-041.3): a burst of previews is refused, not queued
#: for minutes. The checks and builds of a sign are never refused.
MAX_BACKLOG_S = 2.0
#: How long a read that timed out waits before its one retry.
RETRY_BACKOFF_S = 0.5
#: JSON-RPC error codes a provider gives a request over its rate limit
#: (QuickNode's -32007, "50/second request limit reached"), besides HTTP 429.
RATE_LIMIT_CODES = frozenset({-32007})
#: What a rate-limited call says: the provider's own words name the provider
#: (and its billing page), so they go to the log only.
RATE_LIMITED = "the Solana RPC is over its request rate limit"
#: How many turns of the event loop a batch waits for more calls to join it.
BATCH_TURNS = 4
#: How long a rate-limited read waits before its one retry (INV-194).
RATE_RETRY_S = 1.0
#: The read-only methods a call site may share across processes (INV-629).
#: Never a send, a simulation or a blockhash, and never a wallet's own
#: balances (``getBalance``, ``getTokenAccountsByOwner``): those read fresh.
SHAREABLE = frozenset(
    {
        "getAccountInfo",
        "getMultipleAccounts",
        "getProgramAccounts",
        "getTokenLargestAccounts",
        "getSignaturesForAddress",
        "getEpochInfo",
        "getTokenSupply",
        # The chain's recent slot times: ORE's round time left (INV-654).
        "getRecentPerformanceSamples",
    }
)
#: The TTL of a shared read whose call site knows no longer one: a few
#: seconds, so that the users asking at once share one read.
SHARED_TTL_S = 5.0

_fresh: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "solana_rpc_fresh", default=False
)


_scope: contextvars.ContextVar[Optional[float]] = contextvars.ContextVar(
    "solana_rpc_shared", default=None
)


@contextmanager
def shared_reads(ttl_s: float = SHARED_TTL_S) -> Iterator[None]:
    """Every call of a :data:`SHAREABLE` method made inside is shared for
    ``ttl_s`` (unless it gives its own ``shared``): for a read of public data
    only, such as a pool or a list of pools, never one that reads a wallet."""
    if not ttl_s > 0:
        raise ValueError(f"a shared read needs a positive TTL, not {ttl_s}")
    token = _scope.set(ttl_s)
    try:
        yield
    finally:
        _scope.reset(token)


_refusable: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "solana_rpc_refusable", default=False
)


@contextmanager
def refused_when_busy() -> Iterator[None]:
    """SEC-041.3: every priority call made inside (a sign preview's) is
    refused at once (:class:`RpcBusy`) while the writes' lane is booked past
    :data:`MAX_BACKLOG_S`, rather than queued behind it. Each goes in a
    request of its own, so no call of another caller shares its refusal."""
    token = _refusable.set(True)
    try:
        yield
    finally:
        _refusable.reset(token)


@contextmanager
def fresh_reads() -> Iterator[None]:
    """Every call made inside reads the chain, ``shared`` or not: a build, a
    simulation and a signing check never read a shared entry (INV-629)."""
    token = _fresh.set(True)
    try:
        yield
    finally:
        _fresh.reset(token)


def reads_fresh(fn: Callable[P, Awaitable[T]]) -> Callable[P, Awaitable[T]]:
    """``fn``, a coroutine function, run inside :func:`fresh_reads`."""

    @functools.wraps(fn)
    async def run(*args: P.args, **kwargs: P.kwargs) -> T:
        with fresh_reads():
            return await fn(*args, **kwargs)

    return run


class RateLimit:
    """At most ``per_second`` calls a second to the RPC, spaced evenly: each
    request takes its calls' share of the second, and the next one starts
    when that share has passed. A batch counts as its number of calls.

    The schedule is a plain clock reading, set before any await, so it holds
    across event loops and needs no lock."""

    def __init__(self, per_second: float):
        if not per_second > 0:
            raise ValueError("an RPC rate limit needs a positive rate")
        self.per_second = per_second
        self._next = 0.0

    @property
    def batch_max(self) -> int:
        """The most calls one request may carry: no more than a second's."""
        return max(1, min(BATCH_MAX, int(self.per_second)))

    def reserve(self, calls: int) -> float:
        """Take ``calls`` calls' turn; how many seconds to wait before sending."""
        now = time.monotonic()
        start = max(now, self._next)
        self._next = start + calls / self.per_second
        return start - now

    def idle(self) -> bool:
        """No call waits its turn: a reservation now starts now."""
        return self._next <= time.monotonic()

    def backlog(self) -> float:
        """How many seconds of turns are booked ahead of a call now."""
        return max(0.0, self._next - time.monotonic())


class RpcLimit:
    """The process's rate limit in three lanes (INV-984, SEC-041.3),
    ``per_second`` in all.

    Reads take :attr:`reads`. Simulations and the calls of
    :func:`fresh_reads` (:func:`is_priority`) take :attr:`writes`, and sends
    :attr:`sends`: together a :data:`WRITE_SHARE` of the rate, so a backlog
    of reads (one user's burst of wallet reads) never delays them, and the
    sends' own :data:`SEND_SHARE` is behind no burst of previews. A priority
    call also takes the reads' lane while that lane is idle (with no backlog,
    a build is as fast as before), and a send the writes' lane while that
    one is. A ``refusable`` request (:func:`refused_when_busy`) is refused
    (:class:`LaneBusy`) once the writes' lane is booked past
    :data:`MAX_BACKLOG_S`."""

    def __init__(self, per_second: float):
        if not per_second > 0:
            raise ValueError("an RPC rate limit needs a positive rate")
        self.per_second = per_second
        self.sends = RateLimit(per_second * SEND_SHARE)
        self.writes = RateLimit(per_second * (WRITE_SHARE - SEND_SHARE))
        self.reads = RateLimit(
            per_second - self.writes.per_second - self.sends.per_second
        )

    def lane(self, write: bool, send: bool = False) -> RateLimit:
        """The lane a request of ``write`` calls (``send`` when one is a
        send), or of reads, waits in now."""
        if not write or self.reads.idle():
            return self.reads
        if send and not self.writes.idle():
            return self.sends
        return self.writes

    def reserve(
        self, calls: int, *, write: bool, send: bool = False, refusable: bool = False
    ) -> float:
        """Take ``calls`` calls' turn in their lane; how many seconds to wait
        before sending. :class:`LaneBusy` for ``refusable`` calls (a sign
        preview's) while the writes' lane is booked past
        :data:`MAX_BACKLOG_S`."""
        lane = self.lane(write, send)
        if refusable and lane is self.writes and lane.backlog() > MAX_BACKLOG_S:
            raise LaneBusy()
        return lane.reserve(calls)


#: The one rate limit of this process: every :class:`Rpc` shares it, as
#: every call goes to the same provider key. Made at the first call from
#: ``agents_hub.rpc.requests_per_second`` (startup checks it).
_limit: Optional[RpcLimit] = None


def configure(requests_per_second: float) -> None:
    """Set the process's one RPC rate limit, in requests a second. Called once,
    before the first call, with the limit of the configured RPC provider."""
    global _limit
    _limit = RpcLimit(requests_per_second)


def shared_limit() -> RpcLimit:
    if _limit is None:
        raise RuntimeError(
            "the Solana RPC rate limit is not configured: call rpc.configure(requests_per_second) first"
        )
    return _limit


def is_priority(method: str) -> bool:
    """A call of ``method``, made here and now, takes the writes' lane: a
    send, a simulation, or any call inside :func:`fresh_reads`."""
    return method in PRIORITY or _fresh.get()


async def take_turn(
    calls: int = 1,
    *,
    write: bool,
    send: bool = False,
    method: str,
    refusable: bool = False,
) -> None:
    """Wait until the process's rate limit lets ``calls`` calls go to the RPC,
    in a priority lane when ``write`` (:func:`is_priority`), the sends' when
    ``send``. A caller that posts to the RPC itself, not through :class:`Rpc`,
    awaits it before each request. :class:`RpcBusy`, naming ``method``, for
    ``refusable`` calls when the writes' lane is booked too far ahead
    (SEC-041.3)."""
    try:
        wait = shared_limit().reserve(
            calls, write=write, send=send, refusable=refusable
        )
    except LaneBusy:
        raise RpcBusy(method) from None
    if wait > 0:
        await asyncio.sleep(wait)


def _after_turns(loop: asyncio.AbstractEventLoop, turns: int, then) -> None:
    if turns == 0:
        then()
    else:
        loop.call_soon(_after_turns, loop, turns - 1, then)


class Rpc:
    """JSON-RPC calls to one Solana node.

    Calls made in the same turn of the event loop (the branches of one
    ``asyncio.gather``) go to the node as one JSON-RPC batch: one HTTP round
    trip on one connection instead of one each, each opening a connection of
    its own when the others are busy. Each call still answers, or fails, on
    its own. A ``getProgramAccounts`` or a send goes alone (:data:`UNBATCHED`),
    and a request of reads that timed out is sent once more after
    :data:`RETRY_BACKOFF_S`; a send never is.

    Every request waits its turn under the process's one rate limit
    (:func:`shared_limit`, INV-194), in the writes' lane when any of its calls
    is a priority one (:func:`is_priority`, INV-984), and a read the node
    still refuses for its rate is asked once more after :data:`RATE_RETRY_S`."""

    def __init__(self, url: str):
        if not url.strip():
            raise ValueError("an RPC needs a URL")
        self._url = url.strip()
        #: The calls waiting to join a batch, by lane (True: the writes').
        self._pending: dict[bool, list[tuple[str, list, asyncio.Future]]] = {
            False: [],
            True: [],
        }
        #: Shared reads kept in this process: key -> (expires at, result).
        self._kept: dict[str, tuple[float, Any]] = {}
        self._session: Optional[aiohttp.ClientSession] = None

    def _http(self) -> aiohttp.ClientSession:
        """This RPC's session, opened on first use: its connections stay open
        between calls."""
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession()
        return self._session

    async def close(self) -> None:
        if self._session is not None:
            await self._session.close()
            self._session = None

    @property
    def host(self) -> str:
        return host_of(self._url)

    async def call(
        self,
        method: str,
        params: Optional[list] = None,
        *,
        shared: Optional[float] = None,
        valid: Optional[Callable[[Any], bool]] = None,
    ) -> Any:
        """``method``'s ``result``. Raises :class:`RpcError` for an RPC error
        or a node that does not answer.

        ``shared``: a TTL in seconds. The call reads public data, and its
        result is shared with every process for that long (:meth:`_shared`);
        only a method of :data:`SHAREABLE` may be. ``valid``: a shared entry
        it refuses (an account not found yet) is read again."""
        if not _fresh.get():
            if shared is None and method in SHAREABLE:
                shared = _scope.get()
            if shared is not None:
                return await self._shared(method, params or [], shared, valid)
        return await self._ask(method, params or [])

    async def _ask(self, method: str, params: list) -> Any:
        """``method``'s ``result`` from the node, in a batch or alone."""
        loop = asyncio.get_running_loop()
        answer = loop.create_future()
        # The lane is the caller's: a batch is flushed in the first caller's
        # context, not in each one's.
        write = is_priority(method)
        refusable = write and _refusable.get()
        if method in UNBATCHED or refusable:
            self._start([(method, params, answer)], write, refusable)
            return await answer
        pending = self._pending[write]
        if not pending:
            # Sent a few turns later, once the calls the branches of a gather
            # (and the gathers inside them) make have joined.
            _after_turns(loop, BATCH_TURNS, functools.partial(self._flush, write))
        pending.append((method, params, answer))
        return await answer

    async def _shared(
        self,
        method: str,
        params: list,
        ttl_s: float,
        valid: Optional[Callable[[Any], bool]] = None,
    ) -> Any:
        """The result of ``method`` with ``params`` on this node, read at most
        once every ``ttl_s`` in this process; a failed read is not kept, and an
        entry ``valid`` refuses is read again."""
        if method not in SHAREABLE:
            raise ValueError(f"{method} is not a read that may be shared")
        if not ttl_s > 0:
            raise ValueError(f"a shared read needs a positive TTL, not {ttl_s}")
        text = json.dumps([method, params], sort_keys=True, separators=(",", ":"))
        key = f"{method} {hashlib.sha256(text.encode()).hexdigest()[:32]}"
        kept = self._kept.get(key)
        if kept is not None and kept[0] > time.monotonic():
            if valid is None or valid(kept[1]):
                return kept[1]
        value = await self._ask(method, params)
        self._kept[key] = (time.monotonic() + ttl_s, value)
        return value

    def _flush(self, write: bool) -> None:
        pending, self._pending[write] = self._pending[write], []
        # A write's batch fits a second of the writes' lane, whichever lane
        # it waits in.
        limit = shared_limit()
        size = (limit.writes if write else limit.reads).batch_max
        for start in range(0, len(pending), size):
            self._start(pending[start:start + size], write)

    def _start(
        self,
        batch: list[tuple[str, list, asyncio.Future]],
        write: bool,
        refusable: bool = False,
    ) -> None:
        task = asyncio.ensure_future(self._send(batch, write, refusable=refusable))
        _SENDING.add(task)
        task.add_done_callback(_SENDING.discard)

    async def _send(
        self,
        batch: list[tuple[str, list, asyncio.Future]],
        write: bool,
        *,
        refusable: bool = False,
        again: bool = False,
    ) -> None:
        methods = ", ".join(sorted({m for m, _, _ in batch}))
        payloads = [
            {"jsonrpc": "2.0", "id": i, "method": m, "params": p}
            for i, (m, p, _) in enumerate(batch)
        ]
        retry = not any(m in WRITES for m, _, _ in batch)
        try:
            try:
                status, body = await self._post_in_turn(
                    payloads, write, not retry, methods, refusable
                )
            except TimeoutError:
                if not retry:
                    raise
                log.warning(
                    "RPC %s: %s timed out; asking once more", methods, self.host
                )
                await asyncio.sleep(RETRY_BACKOFF_S)
                status, body = await self._post_in_turn(
                    payloads, write, not retry, methods, refusable
                )
        except RpcBusy:
            log.warning("RPC %s: refused, the writes' lane is booked", methods)
            for method, _, answer in batch:
                _settle(answer, RpcBusy(method))
            return
        except Exception as e:  # its message can carry the keyed URL
            log.warning(
                "RPC %s: %s did not answer (%s)", methods, self.host, type(e).__name__
            )
            for method, _, answer in batch:
                _settle(
                    answer,
                    RpcError(
                        method, f"the Solana RPC did not answer ({type(e).__name__})"
                    ),
                )
            return
        if len(batch) == 1:
            envelopes = {0: body}
        elif isinstance(body, list):
            envelopes = {e.get("id"): e for e in body if isinstance(e, dict)}
        else:
            # A node that refuses the batch as a whole answers one envelope.
            envelopes = {i: body for i in range(len(batch))}
        limited = []
        for i, call in enumerate(batch):
            method, _, answer = call
            try:
                result = self._result(method, envelopes.get(i), status)
            except RpcError as e:
                if e.rate_limited and retry and not again:
                    limited.append(call)
                else:
                    _settle(answer, e)
            else:
                if not answer.done():
                    answer.set_result(result)
        if limited:
            log.warning(
                "RPC: %s rate-limited %d of %d call(s); asking once more in %.1fs",
                self.host,
                len(limited),
                len(batch),
                RATE_RETRY_S,
            )
            await asyncio.sleep(RATE_RETRY_S)
            await self._send(limited, write, refusable=refusable, again=True)

    async def _post_in_turn(
        self,
        payloads: list[dict],
        write: bool,
        send: bool,
        methods: str,
        refusable: bool,
    ) -> tuple[int, Any]:
        """:meth:`_post`, once the process's rate limit gives these calls
        their turn in their lane (the sends' when ``send``; refused when
        ``refusable`` and the writes' lane is booked too far ahead)."""
        await take_turn(
            len(payloads), write=write, send=send, method=methods, refusable=refusable
        )
        return await self._post(payloads)

    async def _post(self, payloads: list[dict]) -> tuple[int, Any]:
        """``(HTTP status, body)``."""
        async with self._http().post(
            self._url,
            json=payloads[0] if len(payloads) == 1 else payloads,
            timeout=aiohttp.ClientTimeout(total=TIMEOUT_S),
        ) as resp:
            return resp.status, await resp.json(content_type=None)

    def _result(self, method: str, envelope: Any, status: int) -> Any:
        if not isinstance(envelope, dict):
            raise RpcError(
                method,
                f"the Solana RPC answered {type(envelope).__name__} (HTTP {status}), "
                "not a JSON-RPC envelope",
            )
        error = envelope.get("error")
        if error is None and "result" not in envelope and "code" in envelope:
            # A bare error object, not in an envelope: QuickNode's HTTP 429.
            error = envelope
        if error is not None:
            message = error.get("message") if isinstance(error, dict) else str(error)
            code = error.get("code") if isinstance(error, dict) else None
            if status == 429 or code in RATE_LIMIT_CODES:
                log.warning(
                    "RPC %s: %s rate-limited it (HTTP %s): %s",
                    method,
                    self.host,
                    status,
                    message,
                )
                raise RpcError(
                    method,
                    RATE_LIMITED,
                    error if isinstance(error, dict) else None,
                    rate_limited=True,
                )
            log.warning("RPC %s: %s refused it: %s", method, self.host, message)
            raise RpcError(
                method,
                f"the Solana RPC refused it: {message}",
                error if isinstance(error, dict) else None,
            )
        if "result" not in envelope:
            raise RpcError(method, f"the Solana RPC answered no result (HTTP {status})")
        return envelope["result"]


#: Batches on their way, held until they settle (the loop keeps only a weak
#: reference to a task).
_SENDING: set[asyncio.Future] = set()


def _settle(answer: asyncio.Future, error: RpcError) -> None:
    if not answer.done():
        answer.set_exception(error)


async def rpc_call(
    url: str,
    method: str,
    params: Optional[list] = None,
    *,
    timeout_s: float = TIMEOUT_S,
) -> dict:
    """One JSON-RPC call, in its turn under the rate limit (:func:`take_turn`,
    in the writes' lane for :func:`is_priority`). Returns the whole envelope
    (``result`` or ``error``)."""
    await take_turn(write=is_priority(method), send=method in WRITES, method=method)
    payload = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or []}
    async with aiohttp.ClientSession(
        timeout=aiohttp.ClientTimeout(total=timeout_s)
    ) as session:
        async with session.post(url, json=payload) as resp:
            return await resp.json(content_type=None)


async def probe_rpc(url: str) -> dict:
    """The RPC behind ``url`` (its host only) and its slot. Raises if it does
    not answer."""
    envelope = await rpc_call(url, "getSlot")
    slot = envelope.get("result") if isinstance(envelope, dict) else None
    return {"rpc_host": host_of(url), "slot": slot if isinstance(slot, int) else None}
