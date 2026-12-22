# Small helpers that several routes share.

import json

from fastapi import HTTPException, Request, Response, status
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError


# Stops the request with 422 when it has a body: the endpoint takes none.
# The web app calls http.post(url, null); Angular then sends no body at all.
async def reject_body(request: Request) -> None:
    body = await request.body()
    if body.strip() != b"":
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, detail="This endpoint takes no body."
        )


# FastAPI's answer to a request body that fails its checks (422), made safe for text that
# UTF-8 cannot hold (changed after the PR 9 review, 2026-12-22).
#
# FastAPI repeats each wrong value ("input") in its 422 answer. A lone surrogate (half
# of a character pair, such as "\ud800", which a JSON body may contain) cannot be
# written as UTF-8, so the default answer itself failed with a 500. Here the answer is
# the same, but when it cannot be written as UTF-8, every such character is written as
# a JSON escape (\ud800) instead: still valid JSON, and still a 422.
async def validation_error_answer(request: Request, error: RequestValidationError) -> Response:
    content = {"detail": jsonable_encoder(error.errors())}
    text = json.dumps(content, ensure_ascii=False, separators=(",", ":"))
    try:
        body = text.encode("utf-8")
    except UnicodeEncodeError:
        body = json.dumps(content, ensure_ascii=True, separators=(",", ":")).encode("ascii")
    return Response(
        content=body,
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        media_type="application/json",
    )
