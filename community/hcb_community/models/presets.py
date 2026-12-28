"""The kinds of provider a member can add, and what each one is known to take.

Facts from the providers' public documentation, December 2026. What a single model refuses beyond them is learned from
its own error once and kept with the model (engine._open)."""
from __future__ import annotations

import re
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Kind:
    kind: str
    label: str
    wire: str                           # responses | chat | messages
    base_url: str | None                # None: the member types it
    key: str                            # required | optional | none
    key_url: str | None
    note: str
    local: bool = False                 # runs on the member's own hardware: no price, few calls at once
    parallel: int = 8
    apply_patch: bool = False           # good at Codex's patch format; else robots edit files with the shell
    efforts: tuple[str, ...] = ("low", "medium", "high")
    effort_field: str = ""              # chat wire: "" none, "flat" reasoning_effort, "nested" reasoning.effort
    forced_tools: bool = True           # takes tool_choice "required" and a named tool
    prices: dict = field(default_factory=dict)      # model -> {hit, miss, out}, USD per 1M tokens, the public list
    contexts: dict = field(default_factory=dict)    # model -> its context length, where the provider's list has none
    plan: bool = False                  # a plan the member signs in to (chatgpt.py): no key, no price, one of it


KINDS: dict[str, Kind] = {k.kind: k for k in (
    Kind("openai", "OpenAI", "responses", "https://api.openai.com/v1", "required", "https://platform.openai.com/api-keys",
         "Uses your OpenAI account. OpenAI bills you for every call.", apply_patch=True),
    # (the context lengths: OpenAI's own list of models in its open-source Codex, December 2026)
    Kind("chatgpt", "ChatGPT plan", "responses", "https://api.openai.com/v1", "none", None,
         "Uses the ChatGPT plan you have.", plan=True, parallel=4, apply_patch=True,
         contexts={"gpt-6.3-astra": 272_000, "gpt-6.2-sol": 500_000, "gpt-6.2-astra": 272_000, "gpt-6-astra": 272_000,
                   "gpt-6.1-sol": 500_000, "gpt-6.1-terra": 500_000, "gpt-6-sol": 272_000, "gpt-6-luna": 272_000,
                   "gpt-5.6-sol": 272_000, "gpt-5.6-terra": 272_000, "gpt-5.6-luna": 272_000, "gpt-5.5": 272_000}),
    Kind("anthropic", "Anthropic (Claude)", "messages", "https://api.anthropic.com", "required",
         "https://platform.claude.com/settings/keys",
         "Uses your Claude Console account, not a claude.ai plan. Anthropic bills you for every call.",
         apply_patch=True, forced_tools=False,
         prices={"claude-opus-5-6": {"hit": 0.20, "miss": 4.0, "out": 20.0},
                 "claude-opus-5-5": {"hit": 0.20, "miss": 4.0, "out": 20.0},
                 "claude-opus-5": {"hit": 0.50, "miss": 5.0, "out": 25.0},
                 "claude-opus-4-8": {"hit": 0.50, "miss": 5.0, "out": 25.0},
                 "claude-opus-4-7": {"hit": 0.50, "miss": 5.0, "out": 25.0},
                 "claude-opus-4-6": {"hit": 0.50, "miss": 5.0, "out": 25.0},
                 "claude-sonnet-5-6": {"hit": 0.10, "miss": 2.0, "out": 10.0},
                 "claude-sonnet-5-5": {"hit": 0.10, "miss": 2.0, "out": 10.0},
                 "claude-sonnet-5": {"hit": 0.20, "miss": 2.0, "out": 10.0},
                 "claude-sonnet-4-6": {"hit": 0.30, "miss": 3.0, "out": 15.0},
                 "claude-haiku-5-5": {"hit": 0.01, "miss": 0.10, "out": 0.50},      # 5 x as much for long prompts: times()
                 "claude-haiku-4-5": {"hit": 0.10, "miss": 1.0, "out": 5.0},
                 "claude-fable-5-2": {"hit": 0.20, "miss": 8.0, "out": 40.0},
                 "claude-fable-5-1": {"hit": 0.25, "miss": 10.0, "out": 50.0},
                 "claude-fable-5": {"hit": 1.0, "miss": 10.0, "out": 50.0}}),
    Kind("openrouter", "OpenRouter", "chat", "https://openrouter.ai/api/v1", "required",
         "https://openrouter.ai/settings/keys",
         "One account for models of many makers. Pick one that can use tools.", apply_patch=True,
         effort_field="nested"),
    Kind("deepseek", "DeepSeek", "responses", "https://api.deepseek.com", "required",
         "https://platform.deepseek.com/api_keys", "Uses your DeepSeek account. DeepSeek bills you for every call.",
         apply_patch=True, efforts=("low", "high", "max")),
    Kind("ollama", "Ollama", "chat", "http://127.0.0.1:11434/v1", "none", None,
         "Runs on this computer. Raise its context length to 64,000 or more first: Ollama starts with a short one, "
         "and a robot forgets its task in it.", local=True, parallel=2, effort_field="flat", forced_tools=False),
    Kind("lmstudio", "LM Studio", "chat", "http://127.0.0.1:1234/v1", "optional", None,
         "Runs on this computer. Load the model in LM Studio with a context length of 64,000 or more, and start its "
         "server.", local=True, parallel=2),
    Kind("vllm", "vLLM", "chat", "http://127.0.0.1:8000/v1", "optional", None,
         "Your own vLLM server. Start it with --enable-auto-tool-choice and the tool parser of your model.",
         local=True, parallel=4, effort_field="flat"),
    Kind("custom", "Other (OpenAI compatible)", "chat", None, "optional", None,
         "Any server with a Chat Completions address, for example https://example.com/v1.", parallel=4),
)}


def price(k: Kind, model: str) -> dict | None:
    """The public price of a model; its name may end with a date (claude-haiku-4-5-20251001)."""
    p = k.prices.get(re.sub(r"-\d{8}$", "", model))
    return dict(p) if p else None


def times(k: Kind, model: str, prices: dict | None, tokens: int, at: float) -> tuple[float, float]:
    """What a call of so many input tokens costs of the listed price, input and output: some providers take more for a
    long one, and DeepSeek half outside its busy hours. A DeepSeek price the member typed is taken as it is."""
    if k.kind == "openai" and tokens > 272_000 and re.match(r"gpt-(?!5\.4-(?:mini|nano))(?:5\.[4-9]|[6-9])", model):
        return 2, 1.5
    if k.kind == "anthropic" and tokens > 100_000 and model.startswith("claude-haiku-5-5"):
        return 5, 5
    if k.kind == "deepseek":
        from bizbuilder import llm
        if prices == llm.PRICES.get(model) and not llm.is_peak(at):
            return 0.5, 0.5
    return 1, 1


def listing() -> list[dict]:
    """The presets as the page shows them. A plan is not among them: it is signed in to, not added with a key."""
    return [{"kind": k.kind, "label": k.label, "base_url": k.base_url, "key": k.key, "key_url": k.key_url,
             "note": k.note} for k in KINDS.values() if not k.plan]
