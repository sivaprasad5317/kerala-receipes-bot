"""Gemini API (free tier) client: captions, image prompt and dish suggestions."""
from __future__ import annotations

import json
import logging
import re
from typing import Callable, TypeVar

import requests
from pydantic import BaseModel, ValidationError

from . import http
from .models import DishSuggestion, DraftContent, Recipe

log = logging.getLogger(__name__)

API_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
MAX_ATTEMPTS = 3

T = TypeVar("T", bound=BaseModel)


class GeminiError(Exception):
    pass


VOICE = """You write for a Kerala recipes page on Instagram and Facebook{page}.
Audience: Malayalis in Kerala, the rest of India and the Gulf, plus anyone who loves Kerala food.
Language: clear, simple English only. No Manglish or Malayalam sentences. Dish names may stay in their
usual Kerala form (puttu, appam, avial, payasam), and the Malayalam name in brackets is fine.
Voice: warm and homely, like a friend sharing a family recipe. Natural, not salesy, no slang,
no exaggeration, at most 2-3 emojis."""

DRAFT_TASK = """Write a post for this dish.
Dish: {name}
Malayalam name: {ml}
Notes from the page owner: {notes}

Return ONLY a JSON object with exactly these keys:
{{
  "instagram_caption": string,
  "facebook_caption": string,
  "image_prompt": string
}}

instagram_caption rules (Instagram's current limits):
- Line 1 is the hook: under 110 characters, because Instagram cuts the caption at about 125 characters
  with "... more".
- Then 2 to 4 short lines about taste, texture, memory or when it's eaten.
- Then one call to action (save it, share it with someone, comment, follow{handle}).
- Then a blank line and EXACTLY 5 hashtags, no more (Instagram allows a maximum of 5). Make them specific:
  the dish, Kerala food, and the occasion or cuisine.
- No links (they are not clickable on Instagram).
- 300 to 900 characters in total.

facebook_caption rules:
- Story-like: a short warm memory or context (2-3 sentences),
- a short ingredient list (bullet lines with quantities),
- 4 to 6 numbered steps,
- a friendly closing question, then at most 3 hashtags.

image_prompt rules (the image must look like a real photo, not AI art):
- Describe exactly how THIS dish looks in real life: its true colour, texture and consistency,
  how it is portioned and plated in a Kerala home, and what is usually served with it.
- Serve it the traditional way only where it fits: banana leaf, steel plate, uruli, clay pot (manchatti),
  steel tumbler, coconut shell ladle.
- Mention one simple, believable setting (wooden table, granite kitchen counter, near a window).
- 45-degree or overhead angle, natural daylight.
- No people, no hands, no text, no letters, no logos. No props that don't belong in a Kerala home.
- One paragraph, under 500 characters.
"""

SUGGEST_TASK = """Suggest ONE classic or much-loved Kerala dish for our next post.
It must NOT be any of these (already on the page): {existing}
Prefer variety: rotate between breakfast, curries, seafood, snacks, payasam and festival dishes.
Return ONLY a JSON object: {{"recipe_name": string (the dish name as commonly written in English), "malayalam_name": string (in Malayalam script), "notes": string (one short line: region or occasion)}}"""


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

    def _voice(self) -> str:
        return VOICE.format(page=f' called "{self.page_name}"' if self.page_name else "")

    def generate_text(self, prompt: str, temperature: float = 0.9) -> str:
        self.on_call()  # counts the call against the daily safe limit (raises if reached)
        resp = http.request(
            self.session, "POST", API_URL.format(model=self.model),
            headers={"x-goog-api-key": self.api_key, "Content-Type": "application/json"},
            json={
                "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                "generationConfig": {"responseMimeType": "application/json", "temperature": temperature},
            },
            retries=2,
        )
        if resp.status_code != 200:
            try:
                msg = resp.json().get("error", {}).get("message", "")
            except ValueError:
                msg = resp.text[:200]
            raise GeminiError(f"Gemini HTTP {resp.status_code}: {http.redact(msg)}")
        data = resp.json()
        try:
            parts = data["candidates"][0]["content"]["parts"]
            return "".join(p.get("text", "") for p in parts)
        except (KeyError, IndexError):
            reason = data.get("promptFeedback", {}).get("blockReason") or \
                (data.get("candidates") or [{}])[0].get("finishReason", "no text")
            raise GeminiError(f"Gemini returned no text ({reason})")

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

    def draft(self, recipe: Recipe) -> DraftContent:
        prompt = self._voice() + "\n\n" + DRAFT_TASK.format(
            name=recipe.recipe_name,
            ml=recipe.malayalam_name or "(add the Malayalam name if you know it)",
            notes=recipe.notes or "none",
            handle=f" {self.handle}" if self.handle else "",
        )
        return self.structured(prompt, DraftContent)

    def suggest_dish(self, existing: list[str]) -> DishSuggestion:
        taken = {_norm(n) for n in existing}

        def check(s: DishSuggestion) -> str | None:
            return f'"{s.recipe_name}" is already on the page' if _norm(s.recipe_name) in taken else None

        prompt = self._voice() + "\n\n" + SUGGEST_TASK.format(existing=", ".join(existing[-150:]) or "none yet")
        return self.structured(prompt, DishSuggestion, check=check)
