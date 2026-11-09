"""One-off Vertex reachability probe for a service-account JSON + project.

Not part of the app: used while bringing the AWS LiteLLM Vertex rail up, to
separate "the credentials work" from "the gateway wiring works".

    uv run python scripts/check_vertex.py <credentials.json> <project> [location] [model]
"""

import json
import sys
import urllib.error
import urllib.request

from google.auth.transport.requests import Request
from google.oauth2 import service_account


def main() -> int:
    creds_path, project = sys.argv[1], sys.argv[2]
    location = sys.argv[3] if len(sys.argv) > 3 else "global"
    model = sys.argv[4] if len(sys.argv) > 4 else "gemini-3.7-flash"

    creds = service_account.Credentials.from_service_account_file(
        creds_path, scopes=["https://www.googleapis.com/auth/cloud-platform"]
    )
    creds.refresh(Request())

    if location == "global":
        host = "aiplatform.googleapis.com"
    else:
        host = f"{location}-aiplatform.googleapis.com"
    url = (
        f"https://{host}/v1/projects/{project}/locations/{location}"
        f"/publishers/google/models/{model}:generateContent"
    )
    body = json.dumps(
        {"contents": [{"role": "user", "parts": [{"text": "Reply with: ok"}]}]}
    ).encode()

    request = urllib.request.Request(
        url,
        data=body,
        headers={
            "Authorization": f"Bearer {creds.token}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            payload = response.read().decode()
            print("HTTP", response.status)
            print(payload[:400])
            return 0
    except urllib.error.HTTPError as error:
        print("HTTP", error.code)
        print(error.read().decode()[:600])
        return 1
    except Exception as error:  # noqa: BLE001 — a probe prints whatever it got
        print("ERROR", type(error).__name__, str(error)[:300])
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
