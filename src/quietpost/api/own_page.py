"""Routes that only Quietpost's own UI, or a program on this computer, may use."""

from fastapi import HTTPException, Request, Response

from quietpost.config import get_settings


def own_page_only(request: Request, response: Response) -> None:
    """Refuse a request that a web page other than Quietpost's own UI caused.

    CORS doesn't cover this. It lets a page on any local port read the API, which is
    more than these routes allow, and it doesn't stop another site from sending a POST
    with no body. A browser names the page in Origin, or says in Sec-Fetch-Site that it
    is another one; a program on this computer sends neither.
    """
    response.headers["Cache-Control"] = "no-store"
    origin = request.headers.get("origin")
    if origin is None:
        own = request.headers.get("sec-fetch-site", "none") in ("none", "same-origin")
    else:
        allowed = get_settings().cors_origins
        same = origin.partition("://")[2] == request.headers.get("host")
        own = same or origin in allowed or "*" in allowed
    if not own:
        raise HTTPException(403, "Only Quietpost's own pages can use this.")
