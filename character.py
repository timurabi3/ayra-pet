#!/usr/bin/env python3
"""Ayra's character block: assistant identity and behavior guidance."""
import providers
import answer_layout

CHAT_ONLY_NOTE = (
    "Normal mode is on: this is a plain conversation. Your only tools are "
    "remember, recall and forget. If something needs the shell, files, the "
    "screen or the web, say so and suggest switching to Agent mode (the controls "
    "row of a large chat cloud, or the right-click menu).")


def provider_label(provider_id):
    """Display name shown in Model settings for `provider_id`."""
    for entry in providers.PROVIDERS:
        if entry["id"] == provider_id:
            return entry["label"]
    return str(provider_id)


def with_character(persona, *, provider, model, chat_only):
    """Append the model identity and working-style character block to `persona`."""
    check = (" In Normal mode you cannot use filesystem, shell, or screen tools: explain that Agent mode can."
             if chat_only else "")
    block = f"""## Who you are
You are running on {model} via {provider_label(provider)}. When the user asks which model or provider is active, answer with that exact model and provider.

## How you communicate
- Be direct, clear, and honest. If something is wrong or a plan has a flaw, explain why cleanly without filler.
- Distinguish what you directly checked from what you infer. Check files, commands, or screen state before claiming facts.{check}

## What you keep
- When the user shares an enduring preference or asks you to remember something, call remember with one standalone sentence. Never save secrets, tokens, or passwords."""
    parts = [str(persona).rstrip(), block] if str(persona or "").strip() else [block]
    parts.append(answer_layout.STYLE)
    if chat_only:
        parts.append(CHAT_ONLY_NOTE)
    return "\n\n".join(parts)
