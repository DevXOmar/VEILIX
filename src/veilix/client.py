import csv
import io
import os
from typing import Any

import httpx

from veilix.domain import Error


def base_url() -> str:
    try:
        url = httpx.URL(os.getenv("VEILIX_API", "http://127.0.0.1:8000"))
    except httpx.InvalidURL:
        raise Error("api_url_requires_https_or_loopback") from None
    if (
        not url.host
        or url.userinfo
        or url.query
        or url.fragment
        or (
            url.scheme != "https"
            and not (url.scheme == "http" and url.host in {"127.0.0.1", "localhost", "::1"})
        )
    ):
        raise Error("api_url_requires_https_or_loopback")
    return str(url).rstrip("/")


def request(
    method: str,
    path: str,
    *,
    token: str | None = None,
    timeout: float = 15,
    payload: dict | None = None,
    params: dict | None = None,
) -> Any:
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    try:
        with httpx.Client(base_url=base_url(), timeout=timeout, trust_env=False) as client:
            response = client.request(
                method, f"/v1{path}", json=payload, params=params, headers=headers
            )
        if response.is_error:
            detail = response.json().get("error", {})
            raise Error(str(detail.get("code", "api_request_failed")), response.status_code)
        return None if response.status_code == 204 else response.json()
    except (httpx.HTTPError, ValueError):
        raise Error("api_unavailable", 503) from None


def csv_export(columns: list[str], rows: list[list]) -> str:
    def safe(value: object) -> object:
        if isinstance(value, str) and value.lstrip(" \t\r\n").startswith(("=", "+", "-", "@")):
            return "'" + value
        return value

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow([safe(value) for value in columns])
    writer.writerows([safe(value) for value in row] for row in rows)
    return output.getvalue()
