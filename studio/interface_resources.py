"""Locale and UI token lookup. This module does not import Qt or open a project."""
from functools import lru_cache
import json
from pathlib import Path


ROOT = Path(__file__).parent
LANGUAGES = ("zh", "en")
THEMES = ("light", "dark")


@lru_cache(maxsize=4)
def _load(folder, name):
    path = ROOT / folder / f"{name}.json"
    return json.loads(path.read_text(encoding="utf-8"))


def catalog(language="zh"):
    if language not in LANGUAGES:
        language = "zh"
    try:
        return _load("locales", language)
    except (OSError, ValueError):
        if language == "zh":
            raise
        return _load("locales", "zh")


def text(key, language="zh", **values):
    pattern = catalog(language).get(key) or catalog().get(key) or key
    return pattern.format(**values) if values else pattern


def theme(name="light"):
    return _load("themes", name if name in THEMES else "light")


# Only fixed UI captions are migrated by source. Never look up files, logs, user
# input, editable items or dynamic object names here.
CAPTIONS = {value: key for key, value in catalog().items() if key.startswith(("ui.", "menu."))}


def caption(source, language="zh"):
    key = CAPTIONS.get(source)
    return text(key, language) if key else source
