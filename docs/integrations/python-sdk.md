# Python SDK

The Python SDK is an HTTP client for a running Einheri server.

Install Einheri into your application environment from an approved wheel:

```bash
python -m pip install ./einheri-0.1.2-py3-none-any.whl
```

Minimal use:

```python
from einheri import EinheriClient

with EinheriClient("http://127.0.0.1:8090") as client:
    print(client.health())
    print(client.models())
    print(client.chat("Explain local-first inference.", model="local-fast")["content"])
```

Streaming:

```python
from einheri import EinheriClient

with EinheriClient("http://127.0.0.1:8090") as client:
    for event in client.chat_stream("Write three short bullets.", model="local-fast"):
        if event.get("event") == "response.delta":
            print(event.get("delta", ""), end="", flush=True)
```

Errors:

```python
from einheri import EinheriAPIError, EinheriClient, EinheriConnectionError

try:
    with EinheriClient("http://127.0.0.1:8090") as client:
        print(client.chat("Hello", model="local-fast")["content"])
except EinheriConnectionError as exc:
    print(f"Einheri is unreachable: {exc}")
except EinheriAPIError as exc:
    print(f"Einheri API error {exc.status_code} {exc.code}: {exc}")
```

See [examples/python-client](../../examples/python-client/).
