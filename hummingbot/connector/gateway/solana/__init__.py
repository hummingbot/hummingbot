"""The Solana transaction module: quotes, builds, simulates, signs and sends
Solana transactions in process, in the shapes of Gateway's routes.

Network code is Python (this package); encoding programs' instructions and
their math is Rust (``native/``), exposed through ``condor_tx_py`` (PyO3).
"""
