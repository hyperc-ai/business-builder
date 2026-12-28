"""The provider's deltas as the app and Codex read them: Responses or Chat Completions, streamed or whole.

One object per answer. feed() takes a delta and returns the events to send now; end() closes the answer; fail() says
an error inside a stream that has begun; whole() is the answer as one object."""
from __future__ import annotations

import json
import time
from typing import Any

from .ledger import Usage
from .wires import Count, ProviderError, Raw, Sent, Stop, Text, Thought, ThoughtDone, Tool, new_id


class Responses:
    """The Responses API's events, as Codex reads them."""

    def __init__(self, model: str) -> None:
        self.head = {"id": new_id("resp"), "object": "response", "created_at": int(time.time()), "model": model,
                     "error": None, "incomplete_details": None, "parallel_tool_calls": True, "tools": [],
                     "tool_choice": "auto", "metadata": {}}
        self.output: list[dict] = []
        self.usage: Usage | None = None
        self.stop = Stop()
        self.seq = 0
        self.open: dict | None = None               # the message or reasoning item being written
        self.raw: dict | None = None                # the provider's own final object
        self.begun = False

    # ---- events

    def _event(self, kind: str, **d: Any) -> str:
        self.seq += 1
        body = json.dumps({"type": kind, "sequence_number": self.seq - 1, **d}, ensure_ascii=False)
        return f"event: {kind}\ndata: {body}\n\n"

    def _response(self, status: str, **over: Any) -> dict:
        return {**self.head, "status": status, "output": self.output, "usage": self._usage(), **over}

    def _usage(self) -> dict | None:
        u = self.usage
        if u is None:
            return None
        return {"input_tokens": u.input, "input_tokens_details": {"cached_tokens": u.cached},
                "output_tokens": u.output, "output_tokens_details": {"reasoning_tokens": u.reasoning},
                "total_tokens": u.input + u.output, **({"hcb_estimated": True} if u.estimated else {})}

    def begin(self) -> list[str]:
        """The first events: also what a waiting caller gets while the provider still reads the prompt."""
        if self.begun:
            return []
        self.begun = True
        r = self._response("in_progress")
        return [self._event("response.created", response=r), self._event("response.in_progress", response=r)]

    def alive(self) -> list[str]:
        """An event that says nothing: Codex counts the seconds since the last event, and a comment is none."""
        if not self.begun or self.raw_seen:
            return []
        return [self._event("response.in_progress", response=self._response("in_progress", output=[]))]

    @property
    def raw_seen(self) -> bool:
        return self.raw is not None

    def feed(self, sent: Sent, d: Any) -> list[str]:
        if isinstance(d, Raw):
            return self._raw(d)
        if isinstance(d, Count):
            self.usage = d.usage
            return []
        if isinstance(d, Stop):
            self.stop = d
            return []
        out = self.begin()
        if isinstance(d, Text):
            out += self._text(d.text)
        elif isinstance(d, Thought):
            out += self._thought(d)
        elif isinstance(d, ThoughtDone):
            if self.open is None or self.open["type"] != "reasoning":
                out += self._start(self._reasoning())
            if d.blob:
                self.open["encrypted_content"] = d.blob
            out += self._close()
        elif isinstance(d, Tool):
            out += self._close() + self._tool(sent.names.item(d))
        return out

    def _raw(self, d: Raw) -> list[str]:
        self.begun = True
        self.raw = self.raw or {}
        if d.kind == "response":
            self.raw = d.data
            return []
        if isinstance(d.data.get("response"), dict):
            self.raw = d.data["response"]
        return [f"event: {d.kind}\ndata: {d.text}\n\n"]

    # ---- items

    @staticmethod
    def _reasoning() -> dict:
        return {"type": "reasoning", "id": new_id("rs"), "summary": [], "content": [], "encrypted_content": None}

    def _start(self, item: dict) -> list[str]:
        out = self._close()
        self.open = item
        self.output.append(item)
        return [*out, self._event("response.output_item.added", output_index=len(self.output) - 1,
                                  item={**item, "status": "in_progress"} if item["type"] != "reasoning" else item)]

    def _text(self, text: str) -> list[str]:
        out = []
        if self.open is None or self.open["type"] != "message":
            out += self._start({"type": "message", "id": new_id("msg"), "role": "assistant", "status": "in_progress",
                                "content": []})
            part = {"type": "output_text", "text": "", "annotations": []}
            self.open["content"] = [part]
            out.append(self._event("response.content_part.added", item_id=self.open["id"], content_index=0,
                                   output_index=len(self.output) - 1, part=dict(part)))
        self.open["content"][0]["text"] += text
        out.append(self._event("response.output_text.delta", item_id=self.open["id"], content_index=0,
                               output_index=len(self.output) - 1, delta=text))
        return out

    def _thought(self, d: Thought) -> list[str]:
        out = []
        if self.open is None or self.open["type"] != "reasoning":
            out += self._start(self._reasoning())
        where = {"item_id": self.open["id"], "output_index": len(self.output) - 1}
        if d.summary:
            if not self.open["summary"]:
                self.open["summary"] = [{"type": "summary_text", "text": ""}]
                out.append(self._event("response.reasoning_summary_part.added", summary_index=0,
                                       part={"type": "summary_text", "text": ""}, **where))
            self.open["summary"][0]["text"] += d.text
            out.append(self._event("response.reasoning_summary_text.delta", summary_index=0, delta=d.text, **where))
        else:
            if not self.open["content"]:
                self.open["content"] = [{"type": "reasoning_text", "text": ""}]
            self.open["content"][0]["text"] += d.text
            out.append(self._event("response.reasoning_text.delta", content_index=0, delta=d.text, **where))
        return out

    def _close(self) -> list[str]:
        item, self.open = self.open, None
        if item is None:
            return []
        where = {"item_id": item["id"], "output_index": len(self.output) - 1}
        out = []
        if item["type"] == "message":
            item["status"] = "completed"
            part = item["content"][0]
            out += [self._event("response.output_text.done", content_index=0, text=part["text"], **where),
                    self._event("response.content_part.done", content_index=0, part=part, **where)]
        elif item["summary"]:
            text = item["summary"][0]["text"]
            out += [self._event("response.reasoning_summary_text.done", summary_index=0, text=text, **where),
                    self._event("response.reasoning_summary_part.done", summary_index=0, part=item["summary"][0], **where)]
        elif item["content"]:
            out.append(self._event("response.reasoning_text.done", content_index=0, text=item["content"][0]["text"],
                                   **where))
        return [*out, self._event("response.output_item.done", output_index=len(self.output) - 1, item=item)]

    def _tool(self, item: dict) -> list[str]:
        self.output.append(item)
        field, kind = ("input", "custom_tool_call_input") if item["type"] == "custom_tool_call" else \
            ("arguments", "function_call_arguments")
        where = {"item_id": item["id"], "output_index": len(self.output) - 1}
        return [self._event("response.output_item.added", output_index=len(self.output) - 1,
                            item={**item, field: "", "status": "in_progress"}),
                self._event(f"response.{kind}.delta", delta=item[field], **where),
                self._event(f"response.{kind}.done", **{field: item[field]}, **where),
                self._event("response.output_item.done", output_index=len(self.output) - 1, item=item)]

    # ---- the end

    def _final(self) -> dict:
        if self.stop.reason == "stop":
            return self._response("completed")
        why = "content_filter" if self.stop.reason == "content_filter" else "max_output_tokens"
        return self._response("incomplete", incomplete_details={"reason": why})

    def end(self) -> list[str]:
        if self.raw_seen:
            return []
        out = self.begin() + self._close()
        r = self._final()
        return [*out, self._event(f"response.{r['status']}", response=r)]

    def fail(self, e: ProviderError) -> list[str]:
        out = self.begin()
        # Codex reads the code: these two it does not try again; anything else it does
        code = e.code if e.code == "context_length_exceeded" else "invalid_prompt" if e.status == 400 else e.code
        words = e.words if e.status == 400 else f"{e.code}: {e.words}"
        r = self._response("failed", output=[], error={"code": code, "message": words})
        return [*out, self._event("response.failed", response=r)]

    def whole(self) -> dict:
        if self.raw_seen:
            return self.raw
        self._close()
        return self._final()


class Chat:
    """Chat Completions, for the app's own robots."""

    def __init__(self, model: str, count: bool = True) -> None:
        self.head = {"id": new_id("chatcmpl"), "created": int(time.time()), "model": model}
        self.count = count
        self.text, self.thought, self.calls = "", "", []
        self.usage: Usage | None = None
        self.stop = Stop()
        self.begun = False
        self.kinds: dict[int, str] = {}             # a Responses provider's item index -> its type

    def _chunk(self, delta: dict, finish: str | None = None, **more: Any) -> str:
        d = {**self.head, "object": "chat.completion.chunk", "choices": [{"index": 0, "delta": delta,
                                                                       "finish_reason": finish}], **more}
        return f"data: {json.dumps(d, ensure_ascii=False)}\n\n"

    def begin(self) -> list[str]:
        if self.begun:
            return []
        self.begun = True
        return [self._chunk({"role": "assistant", "content": ""})]

    def alive(self) -> list[str]:
        return []

    def feed(self, sent: Sent, d: Any) -> list[str]:
        if isinstance(d, Count):
            self.usage = d.usage
            return []
        if isinstance(d, Stop):
            self.stop = d
            return []
        out = self.begin()
        if isinstance(d, Raw):
            return out + self._raw(sent, d)
        if isinstance(d, Text):
            self.text += d.text
            out.append(self._chunk({"content": d.text}))
        elif isinstance(d, Thought):
            self.thought += d.text
            out.append(self._chunk({"reasoning_content": d.text}))
        elif isinstance(d, Tool):
            out.append(self._call({"id": d.id, "name": d.name, "arguments": d.arguments}))
        return out

    def _call(self, c: dict) -> str:
        call = {"id": c["id"], "type": "function", "function": {"name": c["name"], "arguments": c["arguments"]}}
        self.calls.append(call)
        return self._chunk({"tool_calls": [{"index": len(self.calls) - 1, **call}]})

    def _raw(self, sent: Sent, d: Raw) -> list[str]:
        """The answer of a provider that speaks Responses, taken apart."""
        if d.kind == "response":
            return [x for i in d.data.get("output") or [] for x in self._item(i, True)]
        if d.kind in ("response.output_text.delta", "response.refusal.delta"):
            self.text += d.data.get("delta") or ""
            return [self._chunk({"content": d.data.get("delta") or ""})]
        if d.kind in ("response.reasoning_text.delta", "response.reasoning_summary_text.delta"):
            self.thought += d.data.get("delta") or ""
            return [self._chunk({"reasoning_content": d.data.get("delta") or ""})]
        if d.kind == "response.output_item.done":
            return self._item(d.data.get("item") or {}, False)
        return []

    def _item(self, i: dict, text: bool) -> list[str]:
        if i.get("type") == "function_call":
            return [self._call({"id": i.get("call_id"), "name": i.get("name"), "arguments": i.get("arguments") or "{}"})]
        if text and i.get("type") == "message":
            t = "".join(str(p.get("text") or p.get("refusal") or "") for p in i.get("content") or [])
            self.text += t
            return [self._chunk({"content": t})]
        return []

    def _finish(self) -> str:
        if self.stop.reason != "stop":
            return self.stop.reason
        return "tool_calls" if self.calls else "stop"

    def _usage(self) -> dict | None:
        u = self.usage
        if u is None:
            return None
        return {"prompt_tokens": u.input, "completion_tokens": u.output, "total_tokens": u.input + u.output,
                "prompt_tokens_details": {"cached_tokens": u.cached},
                "completion_tokens_details": {"reasoning_tokens": u.reasoning},
                **({"hcb_estimated": True} if u.estimated else {})}

    def end(self) -> list[str]:
        out = [*self.begin(), self._chunk({}, self._finish())]
        if self.count and self.usage:
            out.append(f"data: {json.dumps({**self.head, 'object': 'chat.completion.chunk', 'choices': [], 'usage': self._usage()})}\n\n")
        return [*out, "data: [DONE]\n\n"]

    def fail(self, e: ProviderError) -> list[str]:
        return [f"data: {json.dumps(e.body(), ensure_ascii=False)}\n\n"]

    def whole(self) -> dict:
        m: dict[str, Any] = {"role": "assistant", "content": self.text or (None if self.calls else "")}
        if self.thought:
            m["reasoning_content"] = self.thought
        if self.calls:
            m["tool_calls"] = self.calls
        return {**self.head, "object": "chat.completion", "usage": self._usage(),
                "choices": [{"index": 0, "message": m, "finish_reason": self._finish()}]}
