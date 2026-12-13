from __future__ import annotations

from uuid import uuid4

from fastapi import Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette import status

from einheri.api.schemas import ErrorEnvelope
from einheri.orchestration.service import OrchestrationError

ERROR_STATUS = {
    "INVALID_REQUEST": status.HTTP_400_BAD_REQUEST,
    "OLLAMA_UNAVAILABLE": status.HTTP_503_SERVICE_UNAVAILABLE,
    "MODEL_UNAVAILABLE": status.HTTP_503_SERVICE_UNAVAILABLE,
    "INFERENCE_TIMEOUT": status.HTTP_504_GATEWAY_TIMEOUT,
    "INFERENCE_FAILED": status.HTTP_502_BAD_GATEWAY,
    "OUTPUT_TRUNCATED": status.HTTP_502_BAD_GATEWAY,
    "EMPTY_MODEL_RESPONSE": status.HTTP_502_BAD_GATEWAY,
    "REASONING_OUTPUT_LEAK": status.HTTP_502_BAD_GATEWAY,
    "DATABASE_ERROR": status.HTTP_500_INTERNAL_SERVER_ERROR,
    "OFFLINE_POLICY_VIOLATION": status.HTTP_500_INTERNAL_SERVER_ERROR,
    "CLOUD_DISABLED": status.HTTP_403_FORBIDDEN,
    "CLOUD_NOT_ALLOWED": status.HTTP_403_FORBIDDEN,
    "CLOUD_POLICY_VIOLATION": status.HTTP_403_FORBIDDEN,
    "SENSITIVE_CONTENT_BLOCKED": status.HTTP_403_FORBIDDEN,
    "CLOUD_BUDGET_EXCEEDED": status.HTTP_402_PAYMENT_REQUIRED,
    "CLOUD_GATEWAY_UNAVAILABLE": status.HTTP_503_SERVICE_UNAVAILABLE,
    "CLOUD_AUTH_FAILED": status.HTTP_502_BAD_GATEWAY,
    "CLOUD_RATE_LIMITED": status.HTTP_429_TOO_MANY_REQUESTS,
    "CLOUD_TIMEOUT": status.HTTP_504_GATEWAY_TIMEOUT,
    "CLOUD_PROVIDER_ERROR": status.HTTP_502_BAD_GATEWAY,
    "CLOUD_MODEL_UNAVAILABLE": status.HTTP_503_SERVICE_UNAVAILABLE,
    "KNOWLEDGE_DISABLED": status.HTTP_403_FORBIDDEN,
    "KNOWLEDGE_COLLECTION_NOT_FOUND": status.HTTP_404_NOT_FOUND,
    "KNOWLEDGE_RETRIEVAL_FAILED": status.HTTP_502_BAD_GATEWAY,
    "KNOWLEDGE_CONTEXT_EMPTY": status.HTTP_404_NOT_FOUND,
    "KNOWLEDGE_CLOUD_NOT_ALLOWED": status.HTTP_403_FORBIDDEN,
    "COLLECTION_NOT_FOUND": status.HTTP_404_NOT_FOUND,
    "SOURCE_SECURITY_ERROR": status.HTTP_400_BAD_REQUEST,
    "EMBEDDING_MODEL_UNAVAILABLE": status.HTTP_503_SERVICE_UNAVAILABLE,
    "EMBEDDING_FAILED": status.HTTP_502_BAD_GATEWAY,
    "BACKPRESSURE": status.HTTP_503_SERVICE_UNAVAILABLE,
    "CONVERSATIONS_DISABLED": status.HTTP_403_FORBIDDEN,
    "CONVERSATION_NOT_FOUND": status.HTTP_404_NOT_FOUND,
    "CONVERSATION_MESSAGE_NOT_FOUND": status.HTTP_404_NOT_FOUND,
    "CONVERSATION_BUSY": status.HTTP_409_CONFLICT,
    "REQUEST_BOUNDARY_REJECTED": status.HTTP_403_FORBIDDEN,
    "WEBUI_UNAUTHORIZED": status.HTTP_401_UNAUTHORIZED,
    "WEBUI_NOT_BUILT": status.HTTP_503_SERVICE_UNAVAILABLE,
    "INTERNAL_ERROR": status.HTTP_500_INTERNAL_SERVER_ERROR,
}


def request_id(request: Request) -> str:
    value = getattr(request.state, "request_id", None)
    if isinstance(value, str):
        return value
    generated = str(uuid4())
    request.state.request_id = generated
    return generated


def error_response(
    *,
    code: str,
    message: str,
    request_id_value: str | None,
    details: dict | None = None,
) -> JSONResponse:
    envelope = ErrorEnvelope(
        error={
            "code": code,
            "message": message,
            "request_id": request_id_value,
            "details": details or {},
        }
    )
    return JSONResponse(
        status_code=ERROR_STATUS.get(code, status.HTTP_500_INTERNAL_SERVER_ERROR),
        content=jsonable_encoder(envelope.model_dump()),
    )


async def orchestration_exception_handler(
    request: Request,
    exc: OrchestrationError,
) -> JSONResponse:
    return error_response(
        code=exc.code,
        message=exc.message,
        request_id_value=request_id(request),
        details=exc.details,
    )


async def validation_exception_handler(
    request: Request,
    exc: RequestValidationError,
) -> JSONResponse:
    return error_response(
        code="INVALID_REQUEST",
        message="Request validation failed.",
        request_id_value=request_id(request),
        details={"errors": exc.errors()},
    )
