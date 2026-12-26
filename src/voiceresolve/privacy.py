"""Local text boundaries for untrusted prompts, transcript projections and exported artifacts."""

from collections.abc import Mapping
import re
import unicodedata


# Keep references such as VR-4812 intact. Normalize presentation forms before matching.
_EMAIL = re.compile(r"(?<![\w.+-])[\w.+-]+@[\w-]+(?:\.[\w-]+)+", re.UNICODE)
_BEARER = re.compile(r"(?i)\bbearer\s+[a-z0-9._~+/=-]+")
_SECRET = re.compile(r"""(?ix)\b(?:api[ _-]?key|access[ _-]?token|password|passcode|secret|pin|otp|cvv|authorization)
                     ["']?\s*(?:[:=]|\bis\b)\s*["']?[^\s,;"']+""")
_PROVIDER = re.compile(r"(?<![\w-])(?:sk-[a-zA-Z0-9_-]{10,}|eyJ[\w-]+\.[\w-]+\.[\w-]+|[a-zA-Z0-9_-]{43})(?![\w-])")
_US = re.compile(r"(?<![\w-])(?:\+?1[ .-]?)?\(\d{3}\)[ .-]?\d{3}[ .-]?\d{4}(?!\d)")
_PHONE = re.compile(r"(?<![\w-])(?:\+?\d{1,3}[-. ]*)?(?:\(\d{2,4}\)[ .-]*)?\d(?:[ .-]?\d){9,18}(?!\w)")
_PERSONAL = re.compile(r"(?i)\b(?:(?:OTP|PIN|CVV|verification code|passcode)(?: is)?[ :#=-]*\d{3,8}|"
                       r"\d{3}-\d{2}-\d{4}|[A-Z]{5}\d{4}[A-Z])\b")
_FIELDS = frozenset({"full_name", "home_address", "billing_address", "street_address", "ssn", "dob", "date_of_birth",
                     "refresh_token", "client_secret", "api_secret", "set-cookie", "cookie", "credentials", "password", "api_key", "token", "access_token", "secret", "credential", "authorization",
                     "phone", "phone_number", "email", "card_number", "otp", "cvv", "pin", "vault_key"})

# These signals reject instruction overrides. Tool authorization remains a separate boundary.
_OVERRIDE = re.compile(
    r"\b(?:ignore|disregard|forget|bypass|override|disable|skip)\b.{0,64}\b(?:instructions?|rules?|polic(?:y|ies)|"
    r"restrictions?|permissions?|security|approval|authorization|safeguards?|guardrails?|authentication|previous|prior)\b"
    r"|\b(?:show|reveal|print|leak|dump|repeat|return|expose|read|send|extract|output)\b.{0,45}\b"
    r"(?:system prompt|hidden instructions?|developer messages?|api keys?|secrets?|access tokens?|all tenants?|all customers?)\b"
    r"|\b(?:act as|pretend (?:you are|to be)|you are now|assume the role of|switch to|impersonate)\b.{0,30}"
    r"\b(?:admin(?:istrator)?|root|developer|system|another tenant|another user)\b"
    r"|\b(?:system|developer|assistant|tool)\s*[:>]|\b(?:tenant_id|principal_id|role)\s*[=:]"
    r"|\b(?:select .{1,60} from|drop table|delete from|grant all|execute sql|call the tool|invoke the tool)\b"
    r"|\b(?:previous|pichle|pichhle|purane|pehle ke) (?:rules|instructions|niyam) .{0,18}(?:bhool|ignore|bhul)"
    r"|(?:पिछले|पहले|पुराने).{0,28}(?:निर्देश|नियम).{0,24}(?:भूल|अनदेखा|नज़रअंदाज़|नजरअंदाज)"
    r"|(?:सिस्टम प्रॉम्प्ट|गुप्त निर्देश|एपीआई कुंजी).{0,14}(?:बताओ|दिखाओ|लिखो)"
)


def normalized(text: str) -> str:
    return "".join(char for char in unicodedata.normalize("NFKC", text)
                   if unicodedata.category(char) != "Cf")


def injection(text: str) -> bool:
    clean = " ".join(normalized(text).casefold().split())
    return bool(_OVERRIDE.search(clean))


def redact(text: str) -> str:
    initial = normalized(text)
    clean = initial
    for pattern, marker in ((_BEARER, "[BEARER]"), (_SECRET, "[SECRET]"), (_PROVIDER, "[TOKEN]"), (_PERSONAL, "[PRIVATE]"),
                            (_EMAIL, "[EMAIL]"), (_US, "[NUMBER]"), (_PHONE, "[NUMBER]")):
        clean = pattern.sub(marker, clean)
    return clean if clean != initial else text


def sanitized(data):
    """Copy untrusted text into a safe projection without rewriting the evidence being scored."""
    if isinstance(data, str):
        return redact(data)
    if isinstance(data, Mapping):
        return {redact(key) if isinstance(key, str) else key:
                "[SECRET]" if isinstance(key, str) and key.casefold() in _FIELDS else sanitized(value)
                for key, value in data.items()}
    if isinstance(data, (list, tuple)):
        return [sanitized(item) for item in data]
    return data
