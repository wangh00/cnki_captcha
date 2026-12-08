"""Unified CNKI click-word and slider CAPTCHA client."""
from .runtime import prepare_native_runtime
prepare_native_runtime()
from .client import CnkiCaptcha, CaptchaError, CaptchaRateLimited, VerificationResult

__all__ = ["CnkiCaptcha", "CaptchaError", "CaptchaRateLimited", "VerificationResult"]
