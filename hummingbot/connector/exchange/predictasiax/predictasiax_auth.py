from hummingbot.core.web_assistant.auth import AuthBase
from hummingbot.core.web_assistant.connections.data_types import RESTRequest, WSRequest


class PredictasiaxAuth(AuthBase):
    """
    REST requests carry the API key as a bearer token. The key is never sent on the WebSocket:
    the user stream mints a single-use sign-in token over REST and sends it in an AUTH message.
    """

    def __init__(self, api_key: str):
        self.api_key = api_key

    async def rest_authenticate(self, request: RESTRequest) -> RESTRequest:
        headers = dict(request.headers or {})
        headers["Authorization"] = f"Bearer {self.api_key}"
        request.headers = headers
        return request

    async def ws_authenticate(self, request: WSRequest) -> WSRequest:
        return request  # pass-through
