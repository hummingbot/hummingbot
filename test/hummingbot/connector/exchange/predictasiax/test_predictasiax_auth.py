from test.isolated_asyncio_wrapper_test_case import IsolatedAsyncioWrapperTestCase

from hummingbot.connector.exchange.predictasiax.predictasiax_auth import PredictasiaxAuth
from hummingbot.core.web_assistant.connections.data_types import RESTMethod, RESTRequest, WSJSONRequest


class PredictasiaxAuthTests(IsolatedAsyncioWrapperTestCase):
    async def test_rest_authenticate_adds_bearer_token(self):
        auth = PredictasiaxAuth(api_key="sk_live_test")  # noqa: mock
        request = RESTRequest(method=RESTMethod.GET, url="https://api.predictasiax.com/v1/balance",
                              headers={"X-Other": "1"}, is_auth_required=True)
        authenticated = await auth.rest_authenticate(request)
        self.assertEqual("Bearer sk_live_test", authenticated.headers["Authorization"])
        self.assertEqual("1", authenticated.headers["X-Other"])

    async def test_rest_authenticate_without_headers(self):
        auth = PredictasiaxAuth(api_key="sk_live_test")  # noqa: mock
        request = RESTRequest(method=RESTMethod.POST, url="https://api.predictasiax.com/v1/orders",
                              is_auth_required=True)
        authenticated = await auth.rest_authenticate(request)
        self.assertEqual({"Authorization": "Bearer sk_live_test"}, authenticated.headers)

    async def test_ws_authenticate_passes_request_through(self):
        auth = PredictasiaxAuth(api_key="sk_live_test")  # noqa: mock
        request = WSJSONRequest(payload={"method": "AUTH", "token": "wst_x"})
        self.assertIs(request, await auth.ws_authenticate(request))
