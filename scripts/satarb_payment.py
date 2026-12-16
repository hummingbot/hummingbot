# SPDX-License-Identifier: Apache-2.0
"""Customer wallet JSON-RPC via EIP-1193. No key material or transaction submission."""

import base64
import json
import re
import sqlite3
import time
import threading
from http.client import HTTPSConnection
from pathlib import Path

from eth_account import Account
from eth_account.messages import encode_typed_data
from x402.client import x402ClientSync
from x402.http.utils import (
    decode_payment_required_header,
    decode_payment_response_header,
    encode_payment_signature_header,
)
from x402.mechanisms.evm.exact.client import ExactEvmScheme
from x402.schemas import PaymentRequirements

from scripts.satarb_wallet import approve

URL = "https://satarb.globalbtc.workers.dev/v1/report"
NETWORK = "eip155:8453"
USDC = "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913"
MERCHANT = "0xE103509C233C7304d4f67Cf92Fa1c37754A7368c"
FEE = 20000
TRANSFER = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
USED = "0x98de503528ee59b575ef0c0a2576a82497bfc029a5685b209e9ec333479b10a5"


def require(ok):
    if not ok:
        raise ValueError("SATARB payment validation failed")


def address(value):
    require(re.fullmatch("0x[a-fA-F0-9]{40}", value) and int(value, 16))
    return value.lower()


def encode(data):
    return base64.b64encode(json.dumps(data, separators=(",", ":")).encode()).decode()


def decode(headers, name):
    raw = headers.get(name, "")
    require(0 < len(raw) <= 32768)
    return json.loads(base64.b64decode(raw, validate=True))


def parse_challenge(headers, recipient):
    require(address(recipient) == MERCHANT.lower())
    data = decode(headers, "PAYMENT-REQUIRED")
    require(data.get("x402Version") == 2 and data["resource"]["url"] == URL)
    for item in data["accepts"]:
        if (
            item.get("scheme") == "exact"
            and item.get("network") == NETWORK
            and item.get("asset", "").lower() == USDC
            and item.get("amount") == str(FEE)
            and address(item.get("payTo", "")) == address(recipient)
            and type(item.get("maxTimeoutSeconds")) is int
            and 1 <= item["maxTimeoutSeconds"] <= 300
            and item.get("extra") == {"name": "USD Coin", "version": "2"}
        ):
            return item
    raise ValueError("No matching Base USDC offer")


def rpc(method, params):
    """Only read public Base data. Never send signing requests to a node."""
    require(
        method in {"eth_chainId", "eth_getTransactionReceipt", "eth_getBlockByNumber"}
    )
    conn = HTTPSConnection("mainnet.base.org", timeout=60)
    try:
        data = json.dumps(
            {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
        )
        conn.request("POST", "/", data, {"Content-Type": "application/json"})
        response = conn.getresponse()
        require(response.status == 200)
        raw = response.read(2000001)
        require(len(raw) <= 2000000)
        reply = json.loads(raw)
        require(reply.get("id") == 1 and "error" not in reply)
        return reply["result"]
    finally:
        conn.close()


def recovered(typed, sig):
    return Account.recover_message(
        encode_typed_data(full_message=typed), signature=sig
    ).lower()


class PaymentStop(threading.Event):
    def __init__(self):
        super().__init__()
        self._gate = threading.Lock()

    def set(self):
        with self._gate:
            super().set()

    def begin_submission(self):
        with self._gate:
            check_running(self)


def check_running(stop_event):
    if stop_event is not None and stop_event.is_set():
        raise InterruptedError("SATARB payment stopped before submission")


class DesktopSigner:
    """Translate the SDK signer protocol to wallet-standard EIP-712 JSON."""

    def __init__(self, payer, recipient, stop_event=None):
        self.address = payer
        self.recipient = recipient
        self.stop_event = stop_event

    def sign_typed_data(self, domain, types, primary_type, message):
        require(
            primary_type == "TransferWithAuthorization"
            and domain.chain_id == 8453
            and domain.verifying_contract.lower() == USDC
            and domain.name == "USD Coin"
            and domain.version == "2"
            and message["from"] == self.address
            and address(message["to"]) == self.recipient
            and message["value"] == FEE
        )
        fields = {
            name: [{"name": f.name, "type": f.type} for f in fields]
            for name, fields in types.items()
        }
        fields["EIP712Domain"] = [
            {"name": k, "type": v}
            for k, v in [
                ("name", "string"),
                ("version", "string"),
                ("chainId", "uint256"),
                ("verifyingContract", "address"),
            ]
        ]
        typed = {
            "primaryType": primary_type,
            "types": fields,
            "domain": {
                "name": domain.name,
                "version": domain.version,
                "chainId": 8453,
                "verifyingContract": domain.verifying_contract,
            },
            "message": {
                k: "0x" + v.hex() if isinstance(v, bytes) else str(v)
                for k, v in message.items()
            },
        }
        check_running(self.stop_event)
        if self.stop_event is None:
            sig = approve(typed)
        else:
            sig = approve(typed, stop_event=self.stop_event)
        check_running(self.stop_event)
        require(re.fullmatch("0x[0-9a-fA-F]{130}", sig))
        require(recovered(typed, sig) == self.address)
        return bytes.fromhex(sig[2:])


def signature(headers, item, payer, recipient, stop_event=None):
    check_running(stop_event)
    required = decode_payment_required_header(headers["PAYMENT-REQUIRED"])
    required.accepts = [PaymentRequirements.model_validate(item)]
    require(not required.extensions)
    client = x402ClientSync()
    client.register(NETWORK, ExactEvmScheme(DesktopSigner(payer, recipient, stop_event)))
    payload = client.create_payment_payload(required)
    return encode_payment_signature_header(payload), payload.payload["authorization"][
        "nonce"
    ]


def transfer_height(tx, payer, recipient, nonce):
    require(re.fullmatch("0x[0-9a-fA-F]{64}", tx))
    require(rpc("eth_chainId", []) == "0x2105")
    receipt = rpc("eth_getTransactionReceipt", [tx])
    require(receipt and receipt["transactionHash"] == tx and receipt["status"] == "0x1")
    height = receipt["blockNumber"]
    require(
        rpc("eth_getBlockByNumber", [height, False])["hash"] == receipt["blockHash"]
    )
    logs = [
        log
        for log in receipt["logs"]
        if log["address"].lower() == USDC and not log.get("removed")
    ]
    sender = "0x" + payer[2:].zfill(64)
    target = "0x" + recipient[2:].zfill(64)
    require(any(log["topics"] == [USED, sender, nonce] for log in logs))
    outgoing = [log for log in logs if log["topics"][:2] == [TRANSFER, sender]]
    require(
        len(outgoing) == 1
        and outgoing[0]["topics"] == [TRANSFER, sender, target]
        and int(outgoing[0]["data"], 16) == FEE
    )
    return height


def check_finality(height):
    finalized = rpc("eth_getBlockByNumber", ["finalized", False])
    if int(height, 16) > int(finalized["number"], 16):
        raise ValueError(
            "Pending Base finality. Reconcile this order later without signing again."
        )


def purchase(post, body, order, payer, recipient, limit, stop_event=None):
    check_running(stop_event)
    payer, recipient = address(payer), address(recipient)
    require(
        recipient == MERCHANT.lower()
        and payer != recipient
        and re.fullmatch("[a-zA-Z0-9_-]{8,80}", order)
    )
    require(type(limit) is int and limit >= FEE)
    directory = Path.home() / ".satarb"
    directory.mkdir(mode=0o700, exist_ok=True)
    db = sqlite3.connect(directory / "orders.sqlite")
    try:
        with db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS orders(id TEXT PRIMARY KEY,payer TEXT,recipient TEXT,nonce TEXT,tx TEXT UNIQUE,verified INTEGER,report TEXT)"
            )
            db.execute("BEGIN IMMEDIATE")
            count = db.execute(
                "SELECT COUNT(*) FROM orders WHERE payer=?", (payer,)
            ).fetchone()[0]
            require((count + 1) * FEE <= limit)
            db.execute(
                "CREATE TABLE IF NOT EXISTS requests(id TEXT PRIMARY KEY,body BLOB)"
            )
            db.execute("INSERT INTO requests VALUES(?,?)", (order, body))
            db.execute(
                "INSERT INTO orders VALUES(?,?,?,?,NULL,NULL,NULL)",
                (order, payer, recipient, None),
            )
        check_running(stop_event)
        status, headers, _ = post(body, order, None)
        check_running(stop_event)
        require(status == 402)
        item = parse_challenge(headers, recipient)
        require(rpc("eth_chainId", []) == "0x2105")
        check_running(stop_event)
        signed, nonce = signature(headers, item, payer, recipient, stop_event)
        check_running(stop_event)
        with db:
            db.execute("UPDATE orders SET nonce=? WHERE id=?", (nonce, order))
        if isinstance(stop_event, PaymentStop):
            stop_event.begin_submission()
        else:
            check_running(stop_event)
        status, headers, report = post(body, order, signed)
        tx = settled_tx(headers, report, payer)
        with db:
            db.execute("UPDATE orders SET tx=? WHERE id=?", (tx, order))
        require(status == 200 and valid_report(report, payer, tx))
        # Persist the validated response before any blockchain RPC.
        # NULL verified means the report is retained but unverified.
        with db:
            db.execute(
                "UPDATE orders SET tx=?, report=?, verified=NULL WHERE id=?",
                (tx, json.dumps(report, allow_nan=False), order),
            )
        height = transfer_height(tx, payer, recipient, nonce)
        check_finality(height)
        with db:
            db.execute(
                "UPDATE orders SET verified=? WHERE id=?", (int(time.time()), order)
            )
        return report
    finally:
        db.close()


def check_receipt(receipt, payer):
    require(
        isinstance(receipt, dict)
        and receipt.get("success") is True
        and receipt.get("network") == NETWORK
        and address(receipt.get("payer", "")) == payer
        and re.fullmatch("0x[0-9a-fA-F]{64}", receipt.get("transaction", ""))
    )
    if "amount" in receipt:
        require(str(receipt["amount"]) == str(FEE))
    return receipt["transaction"]


def settled_tx(headers, result, payer):
    if "PAYMENT-RESPONSE" in headers:
        decode_payment_response_header(headers["PAYMENT-RESPONSE"])
        return check_receipt(decode(headers, "PAYMENT-RESPONSE"), payer)
    require(isinstance(result, dict))
    return check_receipt(result.get("receipt"), payer)


def valid_report(result, payer, tx):
    if (
        not isinstance(result, dict)
        or "error" in result
        or result.get("success") is False
    ):
        return False
    report = result.get("report")
    receipt = result.get("receipt")
    return (
        isinstance(report, dict)
        and bool(report)
        and "error" not in report
        and isinstance(receipt, dict)
        and "amount" in receipt
        and check_receipt(receipt, payer) == tx
    )


def reconcile(order, *, transaction=None, recover=False):
    """Read-only RPC recheck after finality. Never requests a new signature."""
    db = sqlite3.connect(Path.home() / ".satarb" / "orders.sqlite")
    try:
        payer, recipient, nonce, tx, report = db.execute(
            "SELECT payer,recipient,nonce,tx,report FROM orders WHERE id=?", (order,)
        ).fetchone()
        require(
            recipient == MERCHANT.lower()
            and nonce
            and (not transaction or not tx or transaction == tx)
        )
        tx = tx or transaction
        require(tx)
        check_finality(transfer_height(tx, payer, recipient, nonce))
        with db:
            db.execute(
                "UPDATE orders SET verified=COALESCE(verified,?),tx=? WHERE id=?",
                (int(time.time()), tx, order),
            )
        if report is None and recover:
            from scripts.satarb_report import post

            body = db.execute(
                "SELECT body FROM requests WHERE id=?", (order,)
            ).fetchone()[0]
            status, headers, result = post(body, order, None)
            require(
                status == 200
                and settled_tx(headers, result, payer) == tx
                and valid_report(result, payer, tx)
            )
            report = json.dumps(result, allow_nan=False)
            with db:
                db.execute("UPDATE orders SET report=? WHERE id=?", (report, order))
        if report is None:
            raise ValueError(
                "Settlement verified, report unavailable. Do not pay again."
            )
        result = json.loads(report)
        require(valid_report(result, payer, tx))
        return result
    finally:
        db.close()
