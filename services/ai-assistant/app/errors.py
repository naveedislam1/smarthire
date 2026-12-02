"""Assistant-specific domain errors (rendered by the shared exception handler)."""

from smarthire_common.exceptions import ServiceUnavailableError, SmartHireError


class LLMUnavailableError(ServiceUnavailableError):
    """The LLM provider is unreachable, rate-limited, overloaded or not configured."""

    detail = "The AI assistant is temporarily unavailable; please retry shortly."


class LLMError(SmartHireError):
    """The LLM provider rejected the request (non-retryable)."""

    status_code = 502
    detail = "The AI assistant could not complete this request."


class LLMRefusalError(SmartHireError):
    """The model declined the request (stop_reason == "refusal")."""

    status_code = 422
    detail = "The AI assistant declined to answer this request."
