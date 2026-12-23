from hummingbot.core.api_throttler.data_types import RateLimit

BASE_REST_URL = "https://api.assetfeed.com/api/v2"
MENTIONS_ENDPOINT = "/get_chart_data"

MENTIONS_LIMIT_ID = "assetfeedMentionsLimitID"
# Limit applied by the client itself, so a long list of coins is requested politely.
REQUESTS_PER_MINUTE = 10
MINUTE = 60

RATE_LIMITS = [
    RateLimit(limit_id=MENTIONS_LIMIT_ID, limit=REQUESTS_PER_MINUTE, time_interval=MINUTE),
]

DEFAULT_UPDATE_INTERVAL = 6 * 60 * 60  # seconds
HISTORY_DAYS = 7
DEFAULT_SPIKE_RATIO = 2.0
MIN_BASELINE_MENTIONS = 5.0
MIN_BASELINE_DAYS = 3
MAX_SPIKE_AGE_DAYS = 3  # the data arrives with a delay, an older spike is not news

SKIPPABLE_STATUSES = (404, 422)  # the API has no data for this coin
UNAUTHORIZED_STATUSES = (401, 403)
RATE_LIMITED_STATUS = 429
