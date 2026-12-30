from __future__ import annotations

import hashlib
import json
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Tuple

from hummingbot.connector.derivative.parcl_v4_perpetual import parcl_v4_perpetual_constants as CONSTANTS
from hummingbot.connector.derivative.parcl_v4_perpetual.parcl_v4_perpetual_utils import (
    validate_agent_private_key_hex,
)
from hummingbot.core.web_assistant.auth import AuthBase
from hummingbot.core.web_assistant.connections.data_types import RESTRequest, WSRequest

try:
    from cryptography.hazmat.primitives import serialization as _crypto_serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import (
        Ed25519PrivateKey as _CryptoEd25519PrivateKey,
        Ed25519PublicKey as _CryptoEd25519PublicKey,
    )
    _HAS_CRYPTOGRAPHY = True
except ImportError:
    _HAS_CRYPTOGRAPHY = False

try:
    from nacl.signing import SigningKey as _NaclSigningKey, VerifyKey as _NaclVerifyKey
    _HAS_PYNACL = True
except ImportError:
    _HAS_PYNACL = False


# ---------------------------------------------------------------------------
# Pure-Python RFC 8032 Ed25519 fallback (used only if neither `cryptography`
# nor `PyNaCl` is installed in the host Python environment).
# ---------------------------------------------------------------------------

_ED25519_P = 2**255 - 19
_ED25519_L = 2**252 + 27742317777372353535851937790883648493
_ED25519_D = (-121665 * pow(121666, _ED25519_P - 2, _ED25519_P)) % _ED25519_P
_ED25519_I = pow(2, (_ED25519_P - 1) // 4, _ED25519_P)


def _ed_xrecover(y: int) -> int:
    xx = (y * y - 1) * pow(_ED25519_D * y * y + 1, _ED25519_P - 2, _ED25519_P) % _ED25519_P
    x = pow(xx, (_ED25519_P + 3) // 8, _ED25519_P)
    if (x * x - xx) % _ED25519_P != 0:
        x = (x * _ED25519_I) % _ED25519_P
    if x % 2 != 0:
        x = _ED25519_P - x
    return x


_ED25519_BY = (4 * pow(5, _ED25519_P - 2, _ED25519_P)) % _ED25519_P
_ED25519_BX = _ed_xrecover(_ED25519_BY)
if _ED25519_BX % 2 != 0:
    _ED25519_BX = _ED25519_P - _ED25519_BX
_ED25519_B = (_ED25519_BX % _ED25519_P, _ED25519_BY % _ED25519_P, 1, (_ED25519_BX * _ED25519_BY) % _ED25519_P)
_ED25519_IDENTITY = (0, 1, 1, 0)


def _ed_point_add(p: Tuple[int, int, int, int], q: Tuple[int, int, int, int]) -> Tuple[int, int, int, int]:
    x1, y1, z1, t1 = p
    x2, y2, z2, t2 = q
    a = ((y1 - x1) * (y2 - x2)) % _ED25519_P
    b = ((y1 + x1) * (y2 + x2)) % _ED25519_P
    c = (2 * t1 * t2 * _ED25519_D) % _ED25519_P
    d = (2 * z1 * z2) % _ED25519_P
    e = (b - a) % _ED25519_P
    f = (d - c) % _ED25519_P
    g = (d + c) % _ED25519_P
    h = (b + a) % _ED25519_P
    return ((e * f) % _ED25519_P, (g * h) % _ED25519_P, (f * g) % _ED25519_P, (e * h) % _ED25519_P)


def _ed_scalar_mult(s: int, point: Tuple[int, int, int, int]) -> Tuple[int, int, int, int]:
    result = _ED25519_IDENTITY
    addend = point
    while s > 0:
        if s & 1:
            result = _ed_point_add(result, addend)
        addend = _ed_point_add(addend, addend)
        s >>= 1
    return result


def _ed_encode_point(point: Tuple[int, int, int, int]) -> bytes:
    x, y, z, _ = point
    zinv = pow(z, _ED25519_P - 2, _ED25519_P)
    nx = (x * zinv) % _ED25519_P
    ny = (y * zinv) % _ED25519_P
    encoded = bytearray(ny.to_bytes(32, "little"))
    encoded[31] |= (nx & 1) << 7
    return bytes(encoded)


def _ed_decode_point(data: bytes) -> Tuple[int, int, int, int]:
    if len(data) != 32:
        raise ValueError("Ed25519 point must be 32 bytes")
    raw = bytearray(data)
    sign = (raw[31] >> 7) & 1
    raw[31] &= 0x7F
    y = int.from_bytes(raw, "little")
    if y >= _ED25519_P:
        raise ValueError("Invalid Ed25519 point encoding")
    u = (y * y - 1) % _ED25519_P
    v = (_ED25519_D * y * y + 1) % _ED25519_P
    x2 = (u * pow(v, _ED25519_P - 2, _ED25519_P)) % _ED25519_P
    if x2 == 0:
        if sign == 1:
            raise ValueError("Invalid Ed25519 point sign bit")
        x = 0
    else:
        x = pow(x2, (_ED25519_P + 3) // 8, _ED25519_P)
        if (x * x - x2) % _ED25519_P != 0:
            x = (x * _ED25519_I) % _ED25519_P
        if (x * x - x2) % _ED25519_P != 0:
            raise ValueError("Ed25519 point is not on curve")
        if (x & 1) != sign:
            x = _ED25519_P - x
    return (x, y, 1, (x * y) % _ED25519_P)


def _ed_clamp_seed(seed: bytes) -> Tuple[int, bytes]:
    digest = hashlib.sha512(seed).digest()
    a_bytes = bytearray(digest[:32])
    a_bytes[0] &= 248
    a_bytes[31] &= 127
    a_bytes[31] |= 64
    scalar = int.from_bytes(a_bytes, "little")
    prefix = digest[32:]
    return scalar, prefix


def _pure_ed25519_public_key(seed: bytes) -> bytes:
    scalar, _ = _ed_clamp_seed(seed)
    return _ed_encode_point(_ed_scalar_mult(scalar, _ED25519_B))


def _pure_ed25519_sign(seed: bytes, message: bytes) -> bytes:
    scalar, prefix = _ed_clamp_seed(seed)
    public_key = _ed_encode_point(_ed_scalar_mult(scalar, _ED25519_B))
    r = int.from_bytes(hashlib.sha512(prefix + message).digest(), "little") % _ED25519_L
    r_encoded = _ed_encode_point(_ed_scalar_mult(r, _ED25519_B))
    k = int.from_bytes(hashlib.sha512(r_encoded + public_key + message).digest(), "little") % _ED25519_L
    s = (r + k * scalar) % _ED25519_L
    return r_encoded + s.to_bytes(32, "little")


def _pure_ed25519_verify(public_key: bytes, message: bytes, signature: bytes) -> bool:
    if len(public_key) != 32 or len(signature) != 64:
        return False
    try:
        a_point = _ed_decode_point(public_key)
        r_point = _ed_decode_point(signature[:32])
    except ValueError:
        return False
    s = int.from_bytes(signature[32:], "little")
    if s >= _ED25519_L:
        return False
    k = int.from_bytes(hashlib.sha512(signature[:32] + public_key + message).digest(), "little") % _ED25519_L
    lhs = _ed_scalar_mult(s, _ED25519_B)
    rhs = _ed_point_add(r_point, _ed_scalar_mult(k, a_point))
    return _ed_encode_point(lhs) == _ed_encode_point(rhs)


def verify_ed25519_signature(public_key: bytes, message: bytes, signature: bytes) -> bool:
    """Verify an Ed25519 signature using the best available backend."""
    if _HAS_CRYPTOGRAPHY:
        try:
            _CryptoEd25519PublicKey.from_public_bytes(public_key).verify(signature, message)
            return True
        except Exception:
            return False
    if _HAS_PYNACL:
        try:
            _NaclVerifyKey(public_key).verify(message, signature)
            return True
        except Exception:
            return False
    return _pure_ed25519_verify(public_key, message, signature)


@dataclass(frozen=True)
class SignedEnvelope:
    """Direct Parcl V4 validator signed transaction envelope."""

    body_str: str
    body_bytes: bytes
    signing_bytes: bytes
    nonce: int
    timestamp: int
    signer: List[int]
    signature: List[int]
    chain_id: str

    def as_dict(self) -> Dict[str, Any]:
        return json.loads(self.body_str)


class MonotonicMillisecondNonceAllocator:
    """
    Thread-safe monotonic Unix millisecond nonce allocator per Parcl V4 rules:
    - Reads the live wall clock on every allocation so nonces stay inside
      the validator's `(T - 2 days, T + 1 day)` window.
    - Increments by 1 when multiple transactions are signed within the same ms.
    """

    def __init__(self, time_ms_provider: Optional[Callable[[], int]] = None) -> None:
        self._time_ms_provider = time_ms_provider or (lambda: time.time_ns() // 1_000_000)
        self._lock = threading.Lock()
        self._last_nonce: int = 0

    def allocate(self) -> Tuple[int, int]:
        """Return `(nonce_ms, timestamp_sec)`."""
        with self._lock:
            now_ms = int(self._time_ms_provider())
            nonce = now_ms if now_ms > self._last_nonce else self._last_nonce + 1
            self._last_nonce = nonce
            timestamp = nonce // 1_000
            return nonce, timestamp


def serialize_transaction_json(transaction: Dict[str, Any]) -> str:
    """Serialize a transaction object once using compact JSON (no extra whitespace)."""
    return json.dumps(transaction, separators=(",", ":"), ensure_ascii=False)


def build_signing_bytes(
    chain_id: str,
    transaction_json: str,
    nonce: int,
    timestamp: int,
) -> bytes:
    """
    Construct the exact UTF-8 signing bytes:
        JSON.stringify([chainId, transaction, nonce, timestamp])

    Accepts the pre-serialized `transaction_json` substring so the signed bytes
    and the submitted HTTP envelope are guaranteed to share identical bytes.
    """
    chain_id_json = json.dumps(chain_id, separators=(",", ":"), ensure_ascii=False)
    payload = f"[{chain_id_json},{transaction_json},{int(nonce)},{int(timestamp)}]"
    return payload.encode("utf-8")


class ParclV4PerpetualAuth(AuthBase):
    """
    Local Ed25519 signer for Parcl V4 Agent Keys.

    Supports `cryptography` (preferred), `PyNaCl`, and a pure-Python RFC 8032
    Ed25519 fallback so signing works across all Python environments.
    """

    def __init__(
        self,
        agent_private_key: str,
        chain_id: str = CONSTANTS.CHAIN_IDS[CONSTANTS.DEFAULT_DOMAIN],
        time_ms_provider: Optional[Callable[[], int]] = None,
    ) -> None:
        cleaned_hex = validate_agent_private_key_hex(agent_private_key)
        raw_bytes = bytes.fromhex(cleaned_hex)
        # Accept either 32-byte seed or 64-byte expanded seed||pubkey
        self._seed: bytes = raw_bytes[:32]
        self._chain_id: str = chain_id
        self._nonce_allocator = MonotonicMillisecondNonceAllocator(time_ms_provider=time_ms_provider)

        if _HAS_CRYPTOGRAPHY:
            self._backend = "cryptography"
            self._crypto_key = _CryptoEd25519PrivateKey.from_private_bytes(self._seed)
            self._public_key_bytes: bytes = self._crypto_key.public_key().public_bytes(
                encoding=_crypto_serialization.Encoding.Raw,
                format=_crypto_serialization.PublicFormat.Raw,
            )
        elif _HAS_PYNACL:
            self._backend = "pynacl"
            self._nacl_key = _NaclSigningKey(self._seed)
            self._public_key_bytes = bytes(self._nacl_key.verify_key)
        else:
            self._backend = "pure_python"
            self._public_key_bytes = _pure_ed25519_public_key(self._seed)

    @property
    def backend(self) -> str:
        return self._backend

    @property
    def chain_id(self) -> str:
        return self._chain_id

    @property
    def public_key_bytes(self) -> bytes:
        return self._public_key_bytes

    @property
    def public_key_hex(self) -> str:
        return f"0x{self._public_key_bytes.hex()}"

    def sign_raw(self, message: bytes) -> bytes:
        """Sign arbitrary UTF-8 bytes with the agent's Ed25519 private key."""
        if self._backend == "cryptography":
            return self._crypto_key.sign(message)
        if self._backend == "pynacl":
            return bytes(self._nacl_key.sign(message).signature)
        return _pure_ed25519_sign(self._seed, message)

    def sign_transaction(
        self,
        transaction: Dict[str, Any],
        nonce: Optional[int] = None,
        timestamp: Optional[int] = None,
    ) -> SignedEnvelope:
        """
        Sign a Parcl V4 transaction once and return a `SignedEnvelope` whose
        `body_str` embeds the exact signed `transaction` JSON substring.
        """
        if nonce is None or timestamp is None:
            alloc_nonce, alloc_ts = self._nonce_allocator.allocate()
            nonce = alloc_nonce if nonce is None else int(nonce)
            timestamp = alloc_ts if timestamp is None else int(timestamp)
        else:
            nonce = int(nonce)
            timestamp = int(timestamp)

        tx_json = serialize_transaction_json(transaction)
        signing_bytes = build_signing_bytes(
            chain_id=self._chain_id,
            transaction_json=tx_json,
            nonce=nonce,
            timestamp=timestamp,
        )
        sig_bytes = self.sign_raw(signing_bytes)
        signer_list = list(self._public_key_bytes)
        sig_list = list(sig_bytes)

        chain_id_json = json.dumps(self._chain_id, separators=(",", ":"), ensure_ascii=False)
        signer_json = json.dumps(signer_list, separators=(",", ":"))
        sig_json = json.dumps(sig_list, separators=(",", ":"))
        # Embed `tx_json` verbatim so no re-serialization can ever drift the signed bytes
        body_str = (
            f'{{"transaction":{tx_json},'
            f'"chain_id":{chain_id_json},'
            f'"signer":{signer_json},'
            f'"signature":{sig_json},'
            f'"nonce":{nonce},'
            f'"timestamp":{timestamp}}}'
        )
        return SignedEnvelope(
            body_str=body_str,
            body_bytes=body_str.encode("utf-8"),
            signing_bytes=signing_bytes,
            nonce=nonce,
            timestamp=timestamp,
            signer=signer_list,
            signature=sig_list,
            chain_id=self._chain_id,
        )

    async def rest_authenticate(self, request: RESTRequest) -> RESTRequest:
        """
        Authenticate a Parcl V4 `POST /v1/tx` request by wrapping its transaction
        payload in a locally signed direct envelope.

        Handles both raw transaction dicts and JSON-serialized transaction strings
        produced by Hummingbot's `RESTAssistant.execute_request_and_get_response`.
        """
        headers = dict(request.headers or {})
        headers["Content-Type"] = "application/json"
        request.headers = headers

        if request.data is None:
            return request

        if isinstance(request.data, dict):
            # If caller passed an already-signed envelope, serialize verbatim;
            # otherwise sign the raw transaction variant dict.
            if "signature" in request.data and "signer" in request.data and "transaction" in request.data:
                request.data = json.dumps(request.data, separators=(",", ":"), ensure_ascii=False)
            else:
                signed = self.sign_transaction(request.data)
                request.data = signed.body_str
        elif isinstance(request.data, str):
            try:
                parsed = json.loads(request.data)
            except ValueError:
                return request
            if isinstance(parsed, dict):
                if "signature" in parsed and "signer" in parsed and "transaction" in parsed:
                    # Already a signed JSON envelope string — preserve exact bytes
                    return request
                # Raw transaction dict serialized by RESTAssistant — sign once cleanly
                signed = self.sign_transaction(parsed)
                request.data = signed.body_str
            elif isinstance(parsed, str):
                # Defensive: unwrap if a pre-signed JSON string was json.dumps'd by RESTAssistant
                try:
                    inner = json.loads(parsed)
                except ValueError:
                    return request
                if isinstance(inner, dict) and "signature" in inner and "signer" in inner and "transaction" in inner:
                    request.data = parsed
        return request

    async def ws_authenticate(self, request: WSRequest) -> WSRequest:
        """Parcl V4 WebSocket subscriptions do not require signed auth frames."""
        return request
