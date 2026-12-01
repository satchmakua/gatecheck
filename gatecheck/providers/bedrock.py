"""Hosted provider for Anthropic models on Amazon Bedrock.

Calls the Bedrock Runtime `invoke` endpoint with the Anthropic Messages format,
signing requests with AWS Signature V4 (hand-rolled -- no boto3) so the adapter
stays on the same raw-HTTP path as the others.

Credentials come from the standard AWS environment variables: AWS_ACCESS_KEY_ID,
AWS_SECRET_ACCESS_KEY, optional AWS_SESSION_TOKEN, and a region from AWS_REGION /
AWS_DEFAULT_REGION (default us-east-1).
"""

import hashlib
import hmac
import json
import os
import time
from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote, urlparse

from .. import recording
from ..types import Completion
from ._claude import accepts_sampling
from ._http import post_with_retries
from .base import Provider

_SERVICE = "bedrock"


def _sign(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode(), hashlib.sha256).digest()


def sigv4_headers(
    method: str,
    url: str,
    region: str,
    access_key: str,
    secret_key: str,
    body: bytes = b"",
    service: str = _SERVICE,
    amz_date: str | None = None,
    session_token: str | None = None,
    extra_headers: dict[str, str] | None = None,
) -> dict[str, str]:
    """Build the AWS Signature V4 headers for a request.

    The canonical URI is the path URI-encoded with `quote()`: for non-S3 services
    (Bedrock) AWS encodes the path a second time beyond the wire form, so the caller sends
    a percent-encoded model id and this re-encodes it (the '%' becomes '%25'), matching
    botocore. Query strings are assumed empty, which holds for the Bedrock invoke
    endpoint.

    Args:
        method: The HTTP method, such as "POST".
        url: The full request URL, path already percent-encoded.
        region: The AWS region, such as "us-east-1".
        access_key: The AWS access key id.
        secret_key: The AWS secret access key.
        body: The exact bytes that will be sent.
        service: The AWS service name to sign for.
        amz_date: The signing time as `YYYYMMDDTHHMMSSZ`; defaults to now (UTC). Tests
            pass a fixed one.
        session_token: A temporary-credentials session token, if any.
        extra_headers: More headers to sign; they must also be sent.

    Returns:
        `Authorization` and `X-Amz-Date`, plus `X-Amz-Security-Token` when a session
        token is given.
    """
    parsed = urlparse(url)
    host = parsed.netloc
    canonical_uri = quote(parsed.path or "/", safe="/~")
    canonical_qs = parsed.query
    if amz_date is None:
        amz_date = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    date = amz_date[:8]
    payload_hash = hashlib.sha256(body).hexdigest()

    headers = {"host": host, "x-amz-date": amz_date}
    for k, v in (extra_headers or {}).items():
        headers[k.lower()] = v
    signed_headers = ";".join(sorted(headers))
    canonical_headers = "".join(f"{k}:{headers[k].strip()}\n" for k in sorted(headers))

    canonical_request = "\n".join(
        [method, canonical_uri, canonical_qs, canonical_headers,
         signed_headers, payload_hash])
    scope = f"{date}/{region}/{service}/aws4_request"
    string_to_sign = "\n".join(
        ["AWS4-HMAC-SHA256", amz_date, scope,
         hashlib.sha256(canonical_request.encode()).hexdigest()])

    k_date = _sign(("AWS4" + secret_key).encode(), date)
    k_region = _sign(k_date, region)
    k_service = _sign(k_region, service)
    k_signing = _sign(k_service, "aws4_request")
    signature = hmac.new(k_signing, string_to_sign.encode(), hashlib.sha256).hexdigest()

    auth = (f"AWS4-HMAC-SHA256 Credential={access_key}/{scope}, "
            f"SignedHeaders={signed_headers}, Signature={signature}")
    out = {"Authorization": auth, "X-Amz-Date": amz_date}
    if session_token:
        out["X-Amz-Security-Token"] = session_token
    return out


class BedrockProvider(Provider):
    """Calls Anthropic models through the Bedrock Runtime `invoke` endpoint.

    Args:
        base_url: The endpoint root; defaults to the region's Bedrock Runtime URL.
        region: The AWS region; defaults to AWS_REGION, then AWS_DEFAULT_REGION, then
            us-east-1.
        timeout: Seconds before one HTTP attempt times out.
        max_retries: Retries for transient failures.
        version: The `anthropic_version` to put in the body.

    Attributes:
        name: The provider id, "bedrock".
    """

    name = "bedrock"

    def __init__(self, base_url: str | None = None, region: str | None = None,
                 timeout: float = 120, max_retries: int = 3,
                 version: str = "bedrock-2023-05-31") -> None:
        self.region = (region or os.environ.get("AWS_REGION")
                       or os.environ.get("AWS_DEFAULT_REGION") or "us-east-1")
        self.base_url = (base_url
                         or f"https://bedrock-runtime.{self.region}.amazonaws.com").rstrip("/")
        self.timeout = timeout
        self.max_retries = max_retries
        self.version = version
        self.access_key = os.environ.get("AWS_ACCESS_KEY_ID")
        self.secret_key = os.environ.get("AWS_SECRET_ACCESS_KEY")
        self.session_token = os.environ.get("AWS_SESSION_TOKEN")

    def available(self) -> bool:
        """Report whether AWS credentials are set.

        Returns:
            True when both the access key and the secret key are present.
        """
        return bool(self.access_key and self.secret_key)

    def complete(
        self,
        model: str,
        messages: list[dict[str, str]],
        options: dict[str, Any] | None = None,
    ) -> Completion:
        """Send messages to a Claude model on Bedrock.

        The body is serialized once and those exact bytes are both signed and sent, since
        re-serializing would change the payload hash and invalidate the signature.

        Args:
            model: The Bedrock model id, such as `anthropic.claude-haiku-4-5` (an
                inference-profile prefix like `us.` is fine).
            messages: Chat messages, each with a `role` and `content`.
            options: `max_tokens` (default 1024) and `temperature` are used.

        Returns:
            The response, with the text blocks joined.

        Raises:
            RuntimeError: If the AWS credentials are not set (and no replay is running).
        """
        access_key = self.access_key or recording.placeholder_key()
        secret_key = self.secret_key or recording.placeholder_key()
        if not (access_key and secret_key):
            raise RuntimeError("AWS credentials are not set "
                               "(AWS_ACCESS_KEY_ID / AWS_SECRET_ACCESS_KEY)")
        # Bedrock takes the Anthropic Messages format minus `model`; the system
        # prompt is a separate top-level field.
        system = None
        conversation = []
        for m in messages:
            if m["role"] == "system":
                system = m["content"]
            else:
                conversation.append({"role": m["role"], "content": m["content"]})
        body: dict[str, Any] = {
            "anthropic_version": self.version,
            "messages": conversation,
            "max_tokens": (options or {}).get("max_tokens", 1024),
        }
        if system:
            body["system"] = system
        # Current Claude models reject temperature (see _claude.py).
        if options and "temperature" in options and accepts_sampling(model):
            body["temperature"] = options["temperature"]
        # Serialize ONCE and sign/send the exact same bytes -- re-serializing
        # would change the payload hash and invalidate the signature.
        raw = json.dumps(body).encode()

        # Encode the model id in the path so the wire path matches what we sign
        # (Bedrock ids can contain ':', e.g. inference-profile/versioned ids).
        url = f"{self.base_url}/model/{quote(model, safe='')}/invoke"
        headers = {"content-type": "application/json"}
        headers.update(sigv4_headers(
            "POST", url, self.region, access_key, secret_key,
            body=raw, session_token=self.session_token,
            extra_headers={"content-type": "application/json"}))

        started = time.time()
        resp = post_with_retries(url, headers=headers, content=raw,
                                 timeout=self.timeout, max_retries=self.max_retries)
        data = resp.json()
        text = "".join(b.get("text", "") for b in data.get("content", [])
                       if b.get("type") == "text")
        usage = data.get("usage", {})
        return Completion(
            text=text,
            model=model,
            provider=self.name,
            prompt_tokens=usage.get("input_tokens", 0),
            completion_tokens=usage.get("output_tokens", 0),
            latency_s=round(time.time() - started, 3),
        )
