"""Signing for Slipway transactions: secp256k1 keys, slip1... addresses and the few protobuf messages a trade needs.

Slipway is a Cosmos SDK chain, so a transaction is a standard cosmos.tx.v1beta1.TxRaw signed in SIGN_MODE_DIRECT.
The messages are encoded by hand (a handful of fields) so the connector needs no generated protobuf code.
"""
import hashlib
from decimal import Decimal
from typing import Iterable, List, Optional

from bip_utils import Bech32Encoder, Hash160
from coincurve import PrivateKey

from hummingbot.connector.exchange.slipway import slipway_constants as CONSTANTS


def parse_private_key(private_key_hex: str) -> bytes:
    key = (private_key_hex or "").strip().lower()
    if key.startswith("0x"):
        key = key[2:]
    raw = bytes.fromhex(key)
    if len(raw) != 32:
        raise ValueError("a Slipway private key is 32 bytes (64 hex characters)")
    return raw


def public_key(private_key: bytes) -> bytes:
    """33-byte compressed secp256k1 public key."""
    return PrivateKey(private_key).public_key.format(compressed=True)


def address_of(private_key: bytes) -> str:
    """slip1... address: bech32 of RIPEMD160(SHA256(compressed public key)), as on any Cosmos SDK chain."""
    return Bech32Encoder.Encode(CONSTANTS.ADDRESS_PREFIX, Hash160.QuickDigest(public_key(private_key)))


def sign(private_key: bytes, message: bytes) -> bytes:
    """Cosmos secp256k1 signature: ECDSA over SHA-256, RFC 6979 nonce, 64 bytes r || s with low s."""
    return PrivateKey(private_key).sign_recoverable(message, hasher=lambda m: hashlib.sha256(m).digest())[:64]


# ---- protobuf wire format ----

def _varint(n: int) -> bytes:
    out = bytearray()
    while n > 127:
        out.append((n & 127) | 128)
        n >>= 7
    out.append(n)
    return bytes(out)


def field_bytes(field: int, value: bytes) -> bytes:
    return _varint(field << 3 | 2) + _varint(len(value)) + value


def field_str(field: int, value) -> bytes:
    return field_bytes(field, str(value).encode()) if value else b""


def field_uint(field: int, value: int) -> bytes:
    return _varint(field << 3) + _varint(int(value)) if int(value) else b""


def any_msg(type_url: str, value: bytes) -> bytes:
    return field_str(1, type_url) + field_bytes(2, value)


def to_base_units(amount) -> str:
    """Whole tokens ("2.5") to base units ("2500000"), exactly."""
    d = Decimal(str(amount).strip())
    if d <= 0 or d != d.quantize(CONSTANTS.TICK):
        raise ValueError(f"amount must be positive with at most 6 decimals: {amount}")
    return str(int(d * CONSTANTS.UNIT))


# ---- Slipway exchange messages ----

def place_order_msg(owner: str, market: int, side: str, price: str, quantity: str, immediate: bool = False) -> bytes:
    """MsgPlaceOrder{owner, market_id, side (1 buy, 2 sell), price (decimal string), quantity (base units),
    immediate}. An immediate order trades in the block it lands in and returns what is left."""
    return any_msg(CONSTANTS.MSG_PLACE_ORDER,
                   field_str(1, owner) + field_uint(2, market) + field_uint(3, 2 if side == "sell" else 1)
                   + field_str(4, price) + field_str(5, to_base_units(quantity)) + (field_uint(6, 1) if immediate else b""))


def cancel_order_msg(owner: str, order_id: int) -> bytes:
    return any_msg(CONSTANTS.MSG_CANCEL_ORDER, field_str(1, owner) + field_uint(2, order_id))


# ---- transactions ----

def build_tx(private_key: bytes, msgs: Iterable[bytes], chain_id: str, account_number: int, sequence: int,
             gas: int, fee_denom: str, fee_amount: Optional[str], memo: str = "") -> bytes:
    """Signed TxRaw bytes. fee_amount None sends no fee coins (Slipway's free resting orders and cancels)."""
    msgs: List[bytes] = list(msgs)
    body = b"".join(field_bytes(1, m) for m in msgs) + field_str(2, memo)
    pub = any_msg(CONSTANTS.PUBKEY_TYPE, field_bytes(1, public_key(private_key)))
    # SignerInfo{public_key, mode_info{single{mode: SIGN_MODE_DIRECT}}, sequence}
    signer_info = field_bytes(1, pub) + field_bytes(2, field_bytes(1, field_uint(1, 1))) + field_uint(3, sequence)
    coins = field_bytes(1, field_str(1, fee_denom) + field_str(2, fee_amount)) if fee_amount else b""
    auth_info = field_bytes(1, signer_info) + field_bytes(2, coins + field_uint(2, gas))
    sign_doc = field_bytes(1, body) + field_bytes(2, auth_info) + field_str(3, chain_id) + field_uint(4, account_number)
    return field_bytes(1, body) + field_bytes(2, auth_info) + field_bytes(3, sign(private_key, sign_doc))
