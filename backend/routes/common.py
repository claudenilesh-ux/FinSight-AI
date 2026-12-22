# Small helpers that several routes share.

from fastapi import HTTPException, Request, status


# Stops the request with 422 when it has a body: the endpoint takes none.
# The web app calls http.post(url, null); Angular then sends no body at all.
async def reject_body(request: Request) -> None:
    body = await request.body()
    if body.strip() != b"":
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, detail="This endpoint takes no body."
        )
