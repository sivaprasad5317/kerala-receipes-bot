"""Gemini API (free tier) client: captions, image prompt and dish suggestions."""
from __future__ import annotations

import json
import logging
import re
from typing import Callable, TypeVar

import requests
from pydantic import BaseModel, ValidationError

from . import http
from .models import DraftContent, NewDishDraft, Recipe
from .plan import FB_GUIDE, caption_problem, opening

log = logging.getLogger(__name__)

API_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
MAX_ATTEMPTS = 3
RECENT_DISHES = 80  # dish names sent so Gemini doesn't repeat; older repeats are still caught locally

T = TypeVar("T", bound=BaseModel)


class GeminiError(Exception):
    pass


VOICE = """You write for a Kerala recipes page on Instagram and Facebook{page}.
Audience: Malayalis in Kerala, the rest of India and the Gulf, plus anyone who loves Kerala food.
Language: clear, simple English only. No Manglish or Malayalam sentences. Dish names may stay in their
usual Kerala form (puttu, appam, avial, payasam), and the Malayalam name in brackets is fine.
Voice: warm and homely, like a friend sharing a family recipe. Natural, not salesy, no slang,
no exaggeration, at most 2-3 emojis."""

DISH_HEAD = """Write a post for this dish.
Dish: {name}
Malayalam name: {ml}
Notes from the page owner: {notes}
"""

NEW_DISH_HEAD = """Pick ONE classic or much-loved Kerala dish for our next post, then write the post for it.
It must NOT be any of these (already on the page): {existing}
It is for this content pillar: {pillar}. Pick a dish that fits it.
Favour what works on the page: tea-time snacks, Kerala breakfasts, one-dish classics and festival dishes.
Avoid plain everyday curries (theeyal, pulissery, mutton curry) as a standalone post.
"""

DRAFT_KEYS = """  "instagram_caption": string,
  "facebook_caption": string,
  "image_prompt": string"""

NEW_DISH_KEYS = """  "recipe_name": string (the dish name as commonly written in English),
  "malayalam_name": string (in Malayalam script),
  "notes": string (one short line: region or occasion),
""" + DRAFT_KEYS

RULES = """
Return ONLY a JSON object with exactly these keys:
{{
{keys}
}}

instagram_caption rules:
- Line 1 is the hook, under 110 characters (Instagram cuts at ~125 with "... more").
- Then 2-4 short lines about taste, texture, memory or when it's eaten.
- Then one call to action (save, share, comment or follow{handle}).
- Then a blank line and EXACTLY 5 specific hashtags (dish, Kerala food, occasion or cuisine).
- No links. 300-900 characters in total.

facebook_caption rules (post format: {fmt}):
- {fb_guide}
- Facebook shows about 2 lines before "See more", so the first 2 lines must work alone.
- Then at most 2 hashtags (#KeralaFood and the dish name). No all-caps titles.

Both captions:
- Do not start like any of these recent posts: {avoid}
- Never use: "there is something very comforting", "let me know in the comments", "watch till the end".

image_prompt rules (it must look like a real photo, not AI art):
- Describe exactly how THIS dish looks in real life: true colour, texture, consistency, how it's portioned
  and plated in a Kerala home, and what it's usually served with.
- Traditional serving only where it fits: banana leaf, steel plate, uruli, manchatti, steel tumbler.
- One simple, believable setting (wooden table, granite counter, near a window). 45-degree or overhead angle,
  natural daylight. No people, hands, text or logos.
- One paragraph, under 500 characters.
"""

MAX_OUTPUT_TOKENS = 2048  # a full draft is ~700-900 tokens; this only stops runaway answers


def _norm(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


def _strip_fences(text: str) -> str:
    text = text.strip()
    m = re.match(r"^```(?:json)?\s*(.*?)\s*```$", text, re.S)
    return m.group(1) if m else text


class Gemini:
    def __init__(self, api_key: str, model: str, session: requests.Session | None = None,
                 on_call: Callable[[], None] | None = None, page_name: str = "", handle: str = ""):
        self.api_key = api_key
        self.model = model
        self.session = session or requests.Session()
        self.on_call = on_call or (lambda: None)
        self.page_name = page_name
        self.handle = handle
        self.on_tokens: Callable[[int], None] = lambda n: None
        self.on_thinking_unsupported: Callable[[], None] = lambda: None
        self.thinking_off = True

    def _voice(self) -> str:
        return VOICE.format(page=f' called "{self.page_name}"' if self.page_name else "")

    def _config(self, temperature: float) -> dict:
        cfg = {"responseMimeType": "application/json", "temperature": temperature}
        if self.thinking_off:
            # Captions don't need "thinking": switching it off saves the most tokens (and time).
            cfg["thinkingConfig"] = {"thinkingBudget": 0}
            cfg["maxOutputTokens"] = MAX_OUTPUT_TOKENS
        return cfg

    def generate_text(self, prompt: str, temperature: float = 0.9) -> str:
        self.on_call()  # counts the call against the daily safe limit (raises if reached)
        resp = self._post(prompt, temperature)
        if resp.status_code == 400 and self.thinking_off:
            # Some models reject the "thinking off" / output-cap settings with a plain
            # "invalid argument". Ask again with the model's defaults, and remember if that works.
            log.info("Gemini 400 with thinking off (%s); retrying with the model's defaults",
                     http.redact(resp.text[:200]))
            self.thinking_off = False
            self.on_call()
            resp = self._post(prompt, temperature)
            if resp.status_code == 200:
                self.on_thinking_unsupported()
            else:
                self.thinking_off = True  # the settings weren't the problem
        if resp.status_code != 200:
            try:
                msg = resp.json().get("error", {}).get("message", "")
            except ValueError:
                msg = resp.text[:200]
            raise GeminiError(f"Gemini HTTP {resp.status_code}: {http.redact(msg)}")
        data = resp.json()
        meta = data.get("usageMetadata") or {}
        total = int(meta.get("totalTokenCount") or 0)
        log.info("Gemini tokens: prompt %s, answer %s, thinking %s, total %s", meta.get("promptTokenCount", 0),
                 meta.get("candidatesTokenCount", 0), meta.get("thoughtsTokenCount", 0), total)
        self.on_tokens(total)
        try:
            parts = data["candidates"][0]["content"]["parts"]
            return "".join(p.get("text", "") for p in parts if not p.get("thought"))
        except (KeyError, IndexError):
            reason = data.get("promptFeedback", {}).get("blockReason") or \
                (data.get("candidates") or [{}])[0].get("finishReason", "no text")
            raise GeminiError(f"Gemini returned no text ({reason})")

    def _post(self, prompt: str, temperature: float):
        return http.request(
            self.session, "POST", API_URL.format(model=self.model),
            headers={"x-goog-api-key": self.api_key, "Content-Type": "application/json"},
            json={"contents": [{"role": "user", "parts": [{"text": prompt}]}],
                  "generationConfig": self._config(temperature)},
            retries=2,
        )

    def structured(self, prompt: str, model_cls: type[T], check: Callable[[T], str | None] | None = None) -> T:
        """Ask for JSON and validate it, retrying up to 3 times with the error fed back."""
        feedback = ""
        last_error = ""
        for attempt in range(1, MAX_ATTEMPTS + 1):
            text = self.generate_text(prompt + feedback)
            try:
                obj = model_cls.model_validate(json.loads(_strip_fences(text)))
                problem = check(obj) if check else None
                if not problem:
                    return obj
                last_error = problem
            except json.JSONDecodeError as exc:
                last_error = f"not valid JSON ({exc.msg})"
            except ValidationError as exc:
                last_error = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors())
            log.warning("Gemini attempt %d/%d invalid: %s", attempt, MAX_ATTEMPTS, last_error)
            feedback = (f"\n\nYour previous answer was rejected: {last_error}. "
                        "Fix that and return ONLY the corrected JSON object.")
        raise GeminiError(f"Gemini gave invalid output {MAX_ATTEMPTS} times: {last_error}")

    def _rules(self, keys: str, fmt: str, avoid: list[str]) -> str:
        fmt = fmt if fmt in FB_GUIDE else "photo"
        shown = "; ".join(f'"{a}"' for a in avoid[:12]) or "none"
        return RULES.format(keys=keys, handle=f" {self.handle}" if self.handle else "", fmt=fmt,
                            fb_guide=FB_GUIDE[fmt], avoid=shown)

    @staticmethod
    def _caption_check(avoid: list[str]) -> Callable[[DraftContent], str | None]:
        recent = {opening(a) for a in avoid if a}

        def check(c: DraftContent) -> str | None:
            return caption_problem(c.instagram_caption, recent, "instagram_caption") or \
                caption_problem(c.facebook_caption, recent, "facebook_caption")
        return check

    def draft(self, recipe: Recipe, fmt: str = "photo", avoid: list[str] | None = None) -> DraftContent:
        """`avoid`: first lines of recent captions, so openings don't repeat."""
        avoid = list(avoid or [])
        prompt = self._voice() + "\n\n" + DISH_HEAD.format(
            name=recipe.recipe_name,
            ml=recipe.malayalam_name or "(add the Malayalam name if you know it)",
            notes=recipe.notes or "none",
        ) + self._rules(DRAFT_KEYS, fmt, avoid)
        return self.structured(prompt, DraftContent, check=self._caption_check(avoid))

    def draft_new(self, existing: list[str], fmt: str = "photo", pillar: str = "",
                  avoid: list[str] | None = None) -> NewDishDraft:
        """Pick a new dish AND write its post in one call (half the calls and tokens of two)."""
        taken = {_norm(n) for n in existing}
        avoid = list(avoid or [])
        captions_ok = self._caption_check(avoid)

        def check(s: NewDishDraft) -> str | None:
            if _norm(s.recipe_name) in taken:
                return f'"{s.recipe_name}" is already on the page, pick another dish'
            return captions_ok(s)

        names = ", ".join(existing[-RECENT_DISHES:]) or "none yet"
        prompt = self._voice() + "\n\n" + NEW_DISH_HEAD.format(existing=names, pillar=pillar or "any") \
            + self._rules(NEW_DISH_KEYS, fmt, avoid)
        return self.structured(prompt, NewDishDraft, check=check)
