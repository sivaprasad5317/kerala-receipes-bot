"""Google Sheet storage (tabs "Recipes" and "Config").

All logic works on a small worksheet interface (get_all_values, batch_update,
append_row), so the same code runs against real gspread worksheets and the
in-memory FakeWorksheet used by tests and the mocked dry run.
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Protocol

from .config import IST
from .guardrails import DEFAULTS as GUARDRAIL_DEFAULTS
from .plan import DEFAULT_PLAN
from .models import RECIPE_HEADERS, STATUSES, Recipe

log = logging.getLogger(__name__)

RECIPES_TAB = "Recipes"
CONFIG_TAB = "Config"
CONFIG_HEADERS = ["key", "value"]

DEFAULT_CONFIG = {
    "telegram_update_offset": "0",
    "post_log": "",
    "gemini_calls": "0",
    "gemini_day": "",
    **GUARDRAIL_DEFAULTS,
    "weekly_plan": DEFAULT_PLAN,  # day=format/pillar; formats: reel, photo, recipe_card, text  # posting limits from the content plan; edit them in the Config tab
}

# Config keys a --dry-run may still write: these track real free-tier usage.
USAGE_KEYS = {"gemini_calls", "gemini_day"}


class Worksheet(Protocol):
    def get_all_values(self) -> list[list[str]]: ...
    def batch_update(self, data: list[dict], **kwargs) -> object: ...
    def append_row(self, values: list, **kwargs) -> object: ...


def col_letter(n: int) -> str:
    s = ""
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


def a1(row: int, col: int) -> str:
    return f"{col_letter(col)}{row}"


class FakeWorksheet:
    """In-memory worksheet with the subset of the gspread API we use."""

    def __init__(self, rows: list[list[str]] | None = None):
        self.rows: list[list[str]] = [list(r) for r in (rows or [])]

    def get_all_values(self) -> list[list[str]]:
        width = max((len(r) for r in self.rows), default=0)
        return [[str(c) for c in r] + [""] * (width - len(r)) for r in self.rows]

    def _set(self, row: int, col: int, value) -> None:
        while len(self.rows) < row:
            self.rows.append([])
        r = self.rows[row - 1]
        while len(r) < col:
            r.append("")
        r[col - 1] = "" if value is None else str(value)

    def batch_update(self, data: list[dict], **kwargs) -> None:
        import re
        for item in data:
            m = re.fullmatch(r"([A-Z]+)(\d+)", item["range"])
            col = 0
            for ch in m.group(1):
                col = col * 26 + ord(ch) - 64
            row = int(m.group(2))
            for i, line in enumerate(item["values"]):
                for j, v in enumerate(line):
                    self._set(row + i, col + j, v)

    def append_row(self, values: list, **kwargs) -> None:
        last = 0
        for i, r in enumerate(self.rows, 1):
            if any(str(c).strip() for c in r):
                last = i
        for j, v in enumerate(values, 1):
            self._set(last + 1, j, v)


def now_str() -> str:
    return datetime.now(IST).strftime("%Y-%m-%d %H:%M")


class SheetStore:
    def __init__(self, recipes_ws: Worksheet, config_ws: Worksheet, readonly: bool = False):
        self.recipes_ws = recipes_ws
        self.config_ws = config_ws
        self.readonly = readonly
        self.headers: list[str] = []
        self._recipes: list[Recipe] = []
        self._config: dict[str, str] = {}
        self._config_rows: dict[str, int] = {}
        self.load()

    # ---- construction -------------------------------------------------------
    @classmethod
    def from_service_account(cls, info: dict, sheet_id: str, readonly: bool = False) -> "SheetStore":
        import gspread
        from google.oauth2.service_account import Credentials

        creds = Credentials.from_service_account_info(
            info, scopes=["https://www.googleapis.com/auth/spreadsheets"])
        gc = gspread.authorize(creds)
        return cls.from_spreadsheet(gc.open_by_key(sheet_id), readonly=readonly)

    @classmethod
    def from_spreadsheet(cls, sh, readonly: bool = False) -> "SheetStore":
        import gspread

        def tab(name: str, headers: list[str]):
            try:
                return sh.worksheet(name)
            except gspread.WorksheetNotFound:
                # Creating an empty tab with headers is harmless setup, so dry runs may do it too.
                ws = sh.add_worksheet(title=name, rows=1000, cols=max(len(headers), 2))
                ws.append_row(headers, value_input_option="RAW")
                return ws

        return cls(tab(RECIPES_TAB, RECIPE_HEADERS), tab(CONFIG_TAB, CONFIG_HEADERS), readonly=readonly)

    @classmethod
    def in_memory(cls) -> "SheetStore":
        return cls(FakeWorksheet([RECIPE_HEADERS]), FakeWorksheet([CONFIG_HEADERS]))

    # ---- loading ------------------------------------------------------------
    def load(self) -> None:
        self._load_recipes()
        self._load_config()

    def _write(self, ws: Worksheet, data: list[dict], always: bool = False) -> None:
        if not data:
            return
        if self.readonly and not always:
            log.info("[dry-run] skipped sheet write: %s", ", ".join(d["range"] for d in data))
            return
        ws.batch_update(data, value_input_option="RAW")

    def _load_recipes(self) -> None:
        values = self.recipes_ws.get_all_values()
        if not values or not any(c.strip() for c in values[0]):
            self.headers = list(RECIPE_HEADERS)
            self._write(self.recipes_ws, [{"range": "A1", "values": [self.headers]}])
            values = [self.headers]
        self.headers = [h.strip().lower() for h in values[0]]
        missing = [h for h in RECIPE_HEADERS if h not in self.headers]
        if missing:  # additive: append new columns, never reorder the user's
            start = len(self.headers) + 1
            col_count = getattr(self.recipes_ws, "col_count", None)
            needed = len(self.headers) + len(missing)
            if col_count and needed > col_count and not self.readonly:
                self.recipes_ws.add_cols(needed - col_count)  # Sheets rejects writes outside the grid
            self._write(self.recipes_ws, [{"range": a1(1, start), "values": [missing]}])
            self.headers += missing
        self._recipes = []
        for i, raw in enumerate(values[1:], start=2):
            cells = {h: (raw[j].strip() if j < len(raw) else "") for j, h in enumerate(self.headers)}
            if not cells.get("recipe_name") and not cells.get("id"):
                continue
            r = Recipe(row=i)
            for h in RECIPE_HEADERS:
                if h == "id":
                    try:
                        r.id = int(float(cells["id"])) if cells["id"] else None
                    except ValueError:
                        r.id = None
                else:
                    setattr(r, h, cells.get(h, ""))
            r.status = (r.status or "").lower()
            self._recipes.append(r)

    def _load_config(self) -> None:
        values = self.config_ws.get_all_values()
        if not values or not any(c.strip() for c in values[0]):
            self._write(self.config_ws, [{"range": "A1", "values": [CONFIG_HEADERS]}])
            values = [CONFIG_HEADERS]
        self._config, self._config_rows = {}, {}
        for i, raw in enumerate(values[1:], start=2):
            if raw and raw[0].strip():
                key = raw[0].strip()
                self._config[key] = raw[1].strip() if len(raw) > 1 else ""
                self._config_rows[key] = i
        next_row = max(self._config_rows.values(), default=1) + 1
        new = []
        for key, value in DEFAULT_CONFIG.items():
            if key not in self._config:
                self._config[key] = value
                self._config_rows[key] = next_row
                new.append({"range": a1(next_row, 1), "values": [[key, value]]})
                next_row += 1
        self._write(self.config_ws, new)

    # ---- recipes ------------------------------------------------------------
    def recipes(self) -> list[Recipe]:
        return list(self._recipes)

    def get(self, recipe_id: int) -> Recipe | None:
        return next((r for r in self._recipes if r.id == recipe_id), None)

    def by_status(self, *statuses: str) -> list[Recipe]:
        return sorted((r for r in self._recipes if r.status in statuses), key=lambda r: r.id or 0)

    def next_id(self) -> int:
        return max((r.id or 0 for r in self._recipes), default=0) + 1

    def normalize(self) -> None:
        """Give ids to rows added by hand in the Sheets app and default their status."""
        for r in self._recipes:
            changes = {}
            if r.id is None and r.recipe_name:
                changes["id"] = self.next_id()
                r.id = changes["id"]
            if r.status not in STATUSES:
                if r.status:
                    log.warning("Row %s has unknown status %r, treating as queued", r.row, r.status)
                changes["status"] = "queued"
            if changes:
                self.update(r, **changes)

    def add(self, recipe_name: str, malayalam_name: str = "", notes: str = "", status: str = "queued") -> Recipe:
        r = Recipe(id=self.next_id(), recipe_name=recipe_name.strip(), malayalam_name=malayalam_name.strip(),
                   notes=notes.strip(), status=status, updated_at=now_str())
        last_row = max((x.row for x in self._recipes), default=1)
        r.row = last_row + 1
        row_count = getattr(self.recipes_ws, "row_count", None)
        if row_count and r.row > row_count and not self.readonly:
            self.recipes_ws.add_rows(500)  # Sheets rejects writes outside the grid
        values = [self._cell(r, h) for h in self.headers]
        self._write(self.recipes_ws, [{"range": a1(r.row, 1), "values": [values]}])
        self._recipes.append(r)
        return r

    def _cell(self, r: Recipe, header: str):
        if header not in RECIPE_HEADERS:
            return ""
        v = getattr(r, header)
        return "" if v is None else v

    def update(self, r: Recipe, **changes) -> None:
        changes.setdefault("updated_at", now_str())
        data = []
        for key, value in changes.items():
            if key not in RECIPE_HEADERS:
                raise KeyError(key)
            setattr(r, key, value)
            data.append({"range": a1(r.row, self.headers.index(key) + 1), "values": [[value]]})
        self._write(self.recipes_ws, data)

    def existing_names(self) -> list[str]:
        return [r.recipe_name for r in self._recipes if r.recipe_name]

    # ---- config -------------------------------------------------------------
    def config(self, key: str, default: str = "") -> str:
        return self._config.get(key, default)

    def set_config(self, key: str, value: object) -> None:
        self.set_configs({key: value})

    def set_configs(self, values: dict[str, object]) -> None:
        data, usage_only = [], True
        next_row = max(self._config_rows.values(), default=1) + 1
        for key, value in values.items():
            value = str(value)
            usage_only &= key in USAGE_KEYS
            if key in self._config_rows:
                row = self._config_rows[key]
                data.append({"range": a1(row, 2), "values": [[value]]})
            else:
                row = next_row
                next_row += 1
                self._config_rows[key] = row
                data.append({"range": a1(row, 1), "values": [[key, value]]})
            self._config[key] = value
        self._write(self.config_ws, data, always=usage_only)

    def all_config(self) -> dict[str, str]:
        return dict(self._config)

