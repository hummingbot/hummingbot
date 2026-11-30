"""The Solana wallet a Gateway connector trades with, and signing with it.

The wallet's private key is the connector's connect key (:mod:`.solana_utils`):
``connect`` stores it encrypted with the Hummingbot password, as an exchange's
API keys are, and the connector is made with it.
"""

from __future__ import annotations

import base64
import json

from solders.keypair import Keypair
from solders.message import to_bytes_versioned
from solders.signature import Signature
from solders.transaction import VersionedTransaction


class WalletError(ValueError):
    """A private key that is not one, or a transaction this wallet cannot sign."""


class SolanaAuth:
    """One Solana wallet."""

    def __init__(self, private_key: str):
        """``private_key`` as wallets export it: base58 (Phantom, Solflare)
        or a JSON array of its 64 bytes (``solana-keygen``)."""
        text = private_key.strip()
        try:
            self._keypair = Keypair.from_bytes(bytes(json.loads(text))) if text.startswith("[") \
                else Keypair.from_base58_string(text)
        except (ValueError, TypeError):
            raise WalletError(
                "that is not a Solana private key: give it in base58, or as the JSON array of its 64 bytes"
            ) from None

    @property
    def address(self) -> str:
        return str(self._keypair.pubkey())

    def sign(self, transaction: str, signers: list[str]) -> VersionedTransaction:
        """``transaction`` (base64, as a build hands it: its ephemeral signers
        signed, every other slot empty) signed by this wallet, which must be
        the one signer it still needs."""
        tx = VersionedTransaction.from_bytes(base64.b64decode(transaction))
        message = tx.message
        required = [str(k) for k in message.account_keys[: message.header.num_required_signatures]]
        if signers != [self.address]:
            raise WalletError(f"the transaction is for {', '.join(signers)} to sign, not this wallet ({self.address})")
        if self.address not in required:
            raise WalletError(f"{self.address} is not a signer of this transaction")
        signatures = list(tx.signatures)
        signatures[required.index(self.address)] = self._keypair.sign_message(to_bytes_versioned(message))
        missing = [k for k, s in zip(required, signatures) if s == Signature.default()]
        if missing:
            raise WalletError(f"the transaction still needs the signature of {', '.join(missing)}")
        return VersionedTransaction.populate(message, signatures)
