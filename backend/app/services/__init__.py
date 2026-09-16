"""Application services: the mutable operational state and the DTO mappers.

This package owns everything that is neither a broker adapter nor a database
repository: the WebSocket fan-out (:mod:`app.services.broadcaster`), the
persisted runtime state (:mod:`app.services.runtime_state`), the risk-config
load/save audit trail (:mod:`app.services.config_service`), and the MT5-to-
contract account mapping (:mod:`app.services.account`).
"""
