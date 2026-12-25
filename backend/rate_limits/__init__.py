# API rate limits (spec 14a): how many requests one visitor may send in a minute.
#   settings.py  the limits and the trusted proxies, read from .env
#   visitor.py   which address sent a request, also behind a proxy
#   counter.py   counts the requests in Redis
# routes/rate_limit.py puts them together and answers 429.
