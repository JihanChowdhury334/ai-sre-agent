"""LLM providers behind one small interface.

A provider opens a Conversation. The agent loop only ever does:
    turn = conv.send_user(text)            # first message
    turn = conv.send_tool_results(results) # after running the turn's tool calls
Each conversation keeps the provider's native message history, so provider-specific blocks
(thinking, reasoning) are passed back exactly as they came.

Providers: anthropic (Claude API), bedrock (AWS Converse), openai_compatible (e.g. NVIDIA build.nvidia.com),
and scripted (a fake for tests). Credentials come from the environment / .env only.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field


@dataclass
class ToolCall:
    id: str
    name: str
    args: dict


@dataclass
class Turn:
    text: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0
    stop_reason: str | None = None


class Conversation:
    def send_user(self, text: str) -> Turn: ...
    def send_tool_results(self, results: list[tuple[ToolCall, str]]) -> Turn: ...


class Provider:
    name = "base"
    model: str | None = None

    def conversation(self, system: str, tools: list[dict]) -> Conversation: ...


# ------------------------------------------------------------------ Claude API (official SDK)

class AnthropicProvider(Provider):
    name = "anthropic"
    # Models that take the server-side refusal fallback (`fallbacks: "default"`).
    FALLBACK_MODELS = {"claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-5", "claude-fable-5-1", "claude-fable-5-2"}

    def __init__(self, model: str | None = None, effort: str | None = None):
        import anthropic
        self.client = anthropic.Anthropic()  # ANTHROPIC_API_KEY or `ant auth login` profile
        self.model = model or os.getenv("ANTHROPIC_MODEL", "claude-opus-5-5")
        self.effort = effort or os.getenv("ANTHROPIC_EFFORT", "medium")

    def conversation(self, system, tools):
        return _AnthropicConversation(self, system, [
            {"name": t["name"], "description": t["description"], "input_schema": t["parameters"]} for t in tools
        ])


class _AnthropicConversation(Conversation):
    def __init__(self, p: AnthropicProvider, system: str, tools: list[dict]):
        self.p, self.system, self.tools, self.messages = p, system, tools, []

    def _call(self) -> Turn:
        kwargs = dict(model=self.p.model, max_tokens=16000, system=self.system, tools=self.tools,
                      messages=self.messages, output_config={"effort": self.p.effort},
                      cache_control={"type": "ephemeral"})
        if self.p.model in self.p.FALLBACK_MODELS:
            kwargs.update(betas=["server-side-fallback-2026-07-01"], fallbacks="default")
        resp = self.p.client.beta.messages.create(**kwargs)
        # Pass the content back unchanged (thinking blocks included) on the next request.
        self.messages.append({"role": "assistant", "content": resp.content})
        turn = Turn(input_tokens=resp.usage.input_tokens, output_tokens=resp.usage.output_tokens, stop_reason=resp.stop_reason)
        if resp.stop_reason == "refusal":
            turn.text = "[model declined to continue]"
            return turn
        for block in resp.content:
            if block.type == "text":
                turn.text += block.text
            elif block.type == "tool_use":
                turn.tool_calls.append(ToolCall(block.id, block.name, dict(block.input)))
        return turn

    def send_user(self, text):
        self.messages.append({"role": "user", "content": text})
        return self._call()

    def send_tool_results(self, results):
        self.messages.append({"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": c.id, "content": out} for c, out in results
        ]})
        return self._call()


# ------------------------------------------------------------------ AWS Bedrock (Converse API)

class BedrockProvider(Provider):
    name = "bedrock"

    def __init__(self, model: str | None = None):
        import boto3
        self.client = boto3.client("bedrock-runtime", region_name=os.getenv("AWS_REGION", "us-east-1"))
        self.model = model or os.environ["BEDROCK_MODEL_ID"]

    def conversation(self, system, tools):
        return _BedrockConversation(self, system, {"tools": [
            {"toolSpec": {"name": t["name"], "description": t["description"], "inputSchema": {"json": t["parameters"]}}}
            for t in tools
        ]})


class _BedrockConversation(Conversation):
    def __init__(self, p: BedrockProvider, system: str, tool_config: dict):
        self.p, self.system, self.tool_config, self.messages = p, system, tool_config, []

    def _call(self) -> Turn:
        resp = self.p.client.converse(modelId=self.p.model, system=[{"text": self.system}], messages=self.messages,
                                      toolConfig=self.tool_config, inferenceConfig={"maxTokens": 8000})
        msg = resp["output"]["message"]
        self.messages.append(msg)  # unchanged, reasoning blocks included
        turn = Turn(input_tokens=resp["usage"]["inputTokens"], output_tokens=resp["usage"]["outputTokens"],
                    stop_reason=resp.get("stopReason"))
        for block in msg["content"]:
            if "text" in block:
                turn.text += block["text"]
            elif "toolUse" in block:
                tu = block["toolUse"]
                turn.tool_calls.append(ToolCall(tu["toolUseId"], tu["name"], tu.get("input") or {}))
        return turn

    def send_user(self, text):
        self.messages.append({"role": "user", "content": [{"text": text}]})
        return self._call()

    def send_tool_results(self, results):
        self.messages.append({"role": "user", "content": [
            {"toolResult": {"toolUseId": c.id, "content": [{"text": out}]}} for c, out in results
        ]})
        return self._call()


# ------------------------------------------------------------------ OpenAI-compatible (NVIDIA, vLLM, Ollama, ...)

class OpenAICompatibleProvider(Provider):
    name = "openai_compatible"

    def __init__(self, model: str | None = None):
        from openai import OpenAI
        self.client = OpenAI(base_url=os.getenv("OPENAI_BASE_URL"), api_key=os.environ["OPENAI_API_KEY"], timeout=120, max_retries=3)
        self.model = model or os.getenv("OPENAI_MODEL", "nvidia/nemotron-3.5-super-vl-120b-a12b")

    def conversation(self, system, tools):
        return _OpenAIConversation(self, system, [
            {"type": "function", "function": {"name": t["name"], "description": t["description"], "parameters": t["parameters"]}}
            for t in tools
        ])


class _OpenAIConversation(Conversation):
    def __init__(self, p: OpenAICompatibleProvider, system: str, tools: list[dict]):
        self.p, self.tools = p, tools
        self.messages: list[dict] = [{"role": "system", "content": system}]

    def _call(self) -> Turn:
        resp = self.p.client.chat.completions.create(model=self.p.model, messages=self.messages, tools=self.tools,
                                                     tool_choice="auto", temperature=0, max_tokens=4000)
        msg = resp.choices[0].message
        entry = {"role": "assistant", "content": msg.content or ""}
        turn = Turn(text=msg.content or "", stop_reason=resp.choices[0].finish_reason)
        if resp.usage:
            turn.input_tokens, turn.output_tokens = resp.usage.prompt_tokens, resp.usage.completion_tokens
        if msg.tool_calls:
            entry["tool_calls"] = [tc.model_dump() for tc in msg.tool_calls]
            for tc in msg.tool_calls:
                try:
                    args = json.loads(tc.function.arguments or "{}")
                except ValueError:
                    args = {"_unparseable_arguments": tc.function.arguments}
                turn.tool_calls.append(ToolCall(tc.id, tc.function.name, args))
        self.messages.append(entry)
        return turn

    def send_user(self, text):
        self.messages.append({"role": "user", "content": text})
        return self._call()

    def send_tool_results(self, results):
        for c, out in results:
            self.messages.append({"role": "tool", "tool_call_id": c.id, "content": out})
        return self._call()


# ------------------------------------------------------------------ scripted fake (tests, no key needed)

class ScriptedProvider(Provider):
    """Replays a fixed list of turns. Each turn is a list of (tool_name, args) or a plain text reply."""
    name = "scripted"
    model = "scripted"

    def __init__(self, turns: list):
        self.turns = turns
        self.seen_results: list[list[tuple[ToolCall, str]]] = []

    def conversation(self, system, tools):
        return _ScriptedConversation(self)


class _ScriptedConversation(Conversation):
    def __init__(self, p: ScriptedProvider):
        self.p, self.i = p, 0

    def _next(self) -> Turn:
        if self.i >= len(self.p.turns):
            return Turn(text="(script exhausted)")
        step = self.p.turns[self.i]
        self.i += 1
        if isinstance(step, str):
            return Turn(text=step)
        return Turn(tool_calls=[ToolCall(f"call_{self.i}_{k}", n, a) for k, (n, a) in enumerate(step)],
                    input_tokens=100, output_tokens=20)

    def send_user(self, text):
        return self._next()

    def send_tool_results(self, results):
        self.p.seen_results.append(results)
        return self._next()


def make_provider(name: str | None = None, model: str | None = None) -> Provider:
    name = name or os.getenv("LLM_PROVIDER", "anthropic")
    if name == "anthropic":
        return AnthropicProvider(model)
    if name == "bedrock":
        return BedrockProvider(model)
    if name == "openai_compatible":
        return OpenAICompatibleProvider(model)
    raise ValueError(f"unknown LLM_PROVIDER {name!r} (anthropic | bedrock | openai_compatible)")
