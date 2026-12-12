from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any

import httpx


class EinheriError(RuntimeError):
    pass


class EinheriConnectionError(EinheriError):
    pass


class EinheriAPIError(EinheriError):
    def __init__(
        self,
        message: str,
        *,
        status_code: int,
        code: str | None = None,
        request_id: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.request_id = request_id


class EinheriClient:
    def __init__(self, base_url: str = "http://127.0.0.1:8090", timeout: float = 60.0) -> None:
        self.base_url = base_url.rstrip("/")
        self._client = httpx.Client(base_url=self.base_url, timeout=timeout)

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> EinheriClient:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def health(self) -> dict[str, Any]:
        return self._get("/health")

    def ready(self) -> dict[str, Any]:
        return self._get("/ready", allow_error_status=True)

    def models(self) -> dict[str, Any]:
        return self._get("/v1/models")

    def chat(
        self,
        message: str | list[dict[str, str]],
        *,
        model: str | None = None,
        max_tokens: int | None = None,
        temperature: float | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "messages": _messages(message),
        }
        if model is not None:
            payload["force_model"] = model
        if max_tokens is not None:
            payload["max_tokens"] = max_tokens
        if temperature is not None:
            payload["temperature"] = temperature
        return self._post("/v1/chat", payload)

    def chat_stream(
        self,
        message: str | list[dict[str, str]],
        *,
        model: str | None = None,
        max_tokens: int | None = None,
        temperature: float | None = None,
    ) -> Iterator[dict[str, Any]]:
        payload: dict[str, Any] = {
            "messages": _messages(message),
        }
        if model is not None:
            payload["force_model"] = model
        if max_tokens is not None:
            payload["max_tokens"] = max_tokens
        if temperature is not None:
            payload["temperature"] = temperature
        yield from self._stream("/v1/chat/stream", payload)

    # Conversations. History is stored by the server; each turn sends only the new message.
    # Turn options (model, execution_mode, allow_cloud, sensitivity, knowledge, ...) apply to
    # that turn only and are never stored with the conversation.

    def create_conversation(
        self,
        *,
        title: str | None = None,
        workspace: str | None = None,
        model: str | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {}
        if title is not None:
            payload["title"] = title
        if workspace is not None:
            payload["workspace"] = workspace
        if model is not None:
            payload["model_alias"] = model
        return self._post("/v1/conversations", payload)

    def list_conversations(
        self,
        *,
        limit: int = 20,
        cursor: str | None = None,
        archived: bool = False,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {"limit": limit, "archived": str(archived).lower()}
        if cursor is not None:
            params["cursor"] = cursor
        return self._get("/v1/conversations", params=params)

    def get_conversation(self, conversation_id: str) -> dict[str, Any]:
        return self._get(f"/v1/conversations/{conversation_id}")

    def update_conversation(self, conversation_id: str, **changes: Any) -> dict[str, Any]:
        """Rename, pin, archive, set model_alias, or switch active_leaf_id."""
        return self._request("PATCH", f"/v1/conversations/{conversation_id}", json=changes).json()

    def delete_conversation(self, conversation_id: str) -> None:
        self._request("DELETE", f"/v1/conversations/{conversation_id}")

    def delete_all_conversations(self) -> dict[str, Any]:
        return self._request("DELETE", "/v1/conversations", params={"confirm": "delete-all"}).json()

    def conversation_messages(self, conversation_id: str) -> list[dict[str, Any]]:
        return self._get(f"/v1/conversations/{conversation_id}/messages")["messages"]

    def send_message(
        self,
        conversation_id: str,
        content: str,
        *,
        edit_of: str | None = None,
        **options: Any,
    ) -> Iterator[dict[str, Any]]:
        """Post a user message and stream the reply as server-sent events.

        Pass ``edit_of`` with a user message id to branch an edited version of it.
        """
        payload: dict[str, Any] = {"content": content, **options}
        if edit_of is not None:
            payload["edit_of"] = edit_of
        yield from self._stream(f"/v1/conversations/{conversation_id}/messages", payload)

    def regenerate(
        self,
        conversation_id: str,
        message_id: str,
        **options: Any,
    ) -> Iterator[dict[str, Any]]:
        """Stream a new sibling reply for ``message_id``; the old reply stays as a branch."""
        yield from self._stream(
            f"/v1/conversations/{conversation_id}/messages/{message_id}/regenerate",
            options,
        )

    def cancel_turn(self, conversation_id: str) -> dict[str, Any]:
        return self._request("POST", f"/v1/conversations/{conversation_id}/cancel").json()

    def conversation_cloud_preview(
        self,
        conversation_id: str,
        content: str,
        **options: Any,
    ) -> dict[str, Any]:
        return self._post(
            f"/v1/conversations/{conversation_id}/cloud-preview",
            {"content": content, **options},
        )

    def export_conversation(
        self,
        conversation_id: str,
        *,
        format: str = "json",
    ) -> dict[str, Any] | str:
        response = self._request(
            "GET",
            f"/v1/conversations/{conversation_id}/export",
            params={"format": format},
        )
        return response.text if format == "markdown" else response.json()

    def _stream(self, path: str, payload: dict[str, Any]) -> Iterator[dict[str, Any]]:
        try:
            with self._client.stream("POST", path, json=payload) as response:
                if response.status_code >= 400:
                    response.read()
                self._raise_for_status(response)
                for line in response.iter_lines():
                    if not line.startswith("data: "):
                        continue
                    yield json.loads(line[6:])
        except httpx.RequestError as exc:
            raise EinheriConnectionError(str(exc)) from exc

    def _request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        try:
            response = self._client.request(method, path, **kwargs)
        except httpx.RequestError as exc:
            raise EinheriConnectionError(str(exc)) from exc
        self._raise_for_status(response)
        return response

    def _get(
        self,
        path: str,
        *,
        allow_error_status: bool = False,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        try:
            response = self._client.get(path, params=params)
        except httpx.RequestError as exc:
            raise EinheriConnectionError(str(exc)) from exc
        if not allow_error_status:
            self._raise_for_status(response)
        return response.json()

    def _post(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        try:
            response = self._client.post(path, json=payload)
        except httpx.RequestError as exc:
            raise EinheriConnectionError(str(exc)) from exc
        self._raise_for_status(response)
        return response.json()

    def _raise_for_status(self, response: httpx.Response) -> None:
        if response.status_code < 400:
            return
        code = None
        message = response.text
        request_id = response.headers.get("x-request-id")
        try:
            body = response.json()
        except ValueError:
            body = {}
        error = body.get("error") if isinstance(body, dict) else None
        if isinstance(error, dict):
            code = error.get("code")
            message = error.get("message") or message
            request_id = error.get("request_id") or request_id
        raise EinheriAPIError(
            message,
            status_code=response.status_code,
            code=code,
            request_id=request_id,
        )


def _messages(message: str | list[dict[str, str]]) -> list[dict[str, str]]:
    if isinstance(message, str):
        return [{"role": "user", "content": message}]
    return message
