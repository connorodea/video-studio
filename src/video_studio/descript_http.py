"""Error responses for the alternate editing API. Native Studio routes keep their own errors."""

from fastapi import Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from starlette.exceptions import HTTPException

_CODES = {
    400: "invalid_input",
    401: "unauthorized",
    402: "payment_required",
    403: "forbidden",
    404: "not_found",
    409: "conflict",
    422: "unprocessable_entity",
    429: "rate_limit_exceeded",
}


class DescriptRoute(APIRoute):
    def get_route_handler(self):
        original = super().get_route_handler()

        async def handle(request: Request) -> Response:
            try:
                return await original(request)
            except RequestValidationError:
                # Submitted values and extra field names can contain user data.
                return JSONResponse(
                    {"error": "invalid_input", "message": "Invalid request parameters."}, status_code=400
                )
            except HTTPException as exc:
                if exc.status_code not in _CODES:
                    raise
                return JSONResponse(
                    {"error": _CODES[exc.status_code], "message": exc.detail},
                    status_code=exc.status_code,
                    headers=exc.headers,
                )

        return handle
