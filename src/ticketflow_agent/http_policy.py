"""Reject ambiguous JSON before any business dependency runs."""

import json

from fastapi import Request
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute

MAX_BODY = 32 * 1024


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


class StrictRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def process(request: Request):
            if request.method == "POST":
                try:
                    if (
                        request.query_params
                        or request.headers.get("content-type", "").partition(";")[0].strip().lower()
                        != "application/json"
                    ):
                        raise ValueError
                    if int(request.headers.get("content-length", "0")) > MAX_BODY:
                        raise ValueError
                    if len(request.headers.getlist("content-type")) != 1:
                        raise ValueError
                    content = bytearray()
                    async for chunk in request.stream():
                        if len(content) + len(chunk) > MAX_BODY:
                            raise ValueError
                        content.extend(chunk)
                    # The Starlette body cache is also read by FastAPI's generated handler.
                    request._body = bytes(content)
                    value = json.loads(content.decode("utf8"), object_pairs_hook=unique_object)
                    if not isinstance(value, dict):
                        raise ValueError
                    # Detect unpaired surrogates from escaped JSON before they reach the planner.
                    json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf8")
                except (ValueError, RecursionError):
                    return JSONResponse(
                        {"outcome": "invalid", "answer": "需要字段唯一、格式正确的 JSON 请求。"},
                        status_code=422,
                        headers={"Cache-Control": "no-store"},
                    )
            response = await handler(request)
            response.headers["Cache-Control"] = "no-store"
            return response

        return process
