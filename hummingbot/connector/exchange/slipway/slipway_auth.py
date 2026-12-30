from hummingbot.connector.exchange.slipway.slipway_signer import address_of, parse_private_key
from hummingbot.core.web_assistant.auth import AuthBase
from hummingbot.core.web_assistant.connections.data_types import RESTRequest, WSRequest


class SlipwayAuth(AuthBase):
    """Holds the trading key, which signs transactions locally and is never sent anywhere, and the optional
    access code the practice exchange asks for on every request (mainnet needs none)."""

    def __init__(self, private_key_hex: str, access_code: str = ""):
        self.access_code = access_code or ""
        self.private_key = parse_private_key(private_key_hex) if (private_key_hex or "").strip() else b""
        self.address = address_of(self.private_key) if self.private_key else ""

    def headers(self) -> dict:
        return {"Authorization": "Bearer " + self.access_code} if self.access_code else {}

    async def rest_authenticate(self, request: RESTRequest) -> RESTRequest:
        headers = dict(request.headers or {})
        headers.update(self.headers())
        request.headers = headers
        return request

    async def ws_authenticate(self, request: WSRequest) -> WSRequest:
        return request  # no websockets: the block stream is server-sent events over HTTP
