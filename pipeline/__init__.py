import os

# Every HTTP request a step makes, a line each, when a run asks for them (pipeline/request_log.py). Here, so
# it's in place before any step's module makes its first request.
if os.environ.get("PUBLICK_REQUEST_LOG"):
    from pipeline import request_log

    request_log.install(os.environ["PUBLICK_REQUEST_LOG"])
