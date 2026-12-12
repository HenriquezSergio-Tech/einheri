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

Conversations (server-side history; each turn sends only the new message):

```python
from einheri import EinheriClient

with EinheriClient("http://127.0.0.1:8090") as client:
    conversation = client.create_conversation(title="Release notes", model="local-fast")
    cid = conversation["conversation_id"]
    for event in client.send_message(cid, "Draft a two-line summary."):
        if event.get("event") == "response.delta":
            print(event.get("delta", ""), end="", flush=True)
    print()
    messages = client.conversation_messages(cid)
    # Regenerate the last reply; the previous reply stays as a branch.
    for event in client.regenerate(cid, messages[-1]["message_id"]):
        pass
    print(client.export_conversation(cid, format="markdown"))
```

Other methods: `list_conversations`, `get_conversation`, `update_conversation` (rename,
pin, archive, `active_leaf_id`), `delete_conversation`, `delete_all_conversations`,
`cancel_turn`, and `conversation_cloud_preview`. Keyword options on `send_message` and
`regenerate` (`execution_mode`, `allow_cloud`, `sensitivity`, `knowledge`, and so on)
apply to that turn only. Pass `edit_of=<user message id>` to `send_message` to branch an
edited message.

See [examples/python-client](../../examples/python-client/).
