"""Profile storage: built-in examples (shipped with the package) plus user profiles on disk."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from typing import Optional

import yaml
from pydantic import ValidationError

from .profile import Profile

NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")


class ProfileError(Exception):
    """Invalid profile text or name; ``problems`` holds readable messages."""

    def __init__(self, problems: list[str]):
        super().__init__("; ".join(problems))
        self.problems = problems


def parse_profile(text: str | bytes, content_type: str = "yaml") -> Profile:
    """Parse YAML or JSON text (JSON is valid YAML) into a validated ``Profile``."""
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ProfileError([f"not valid YAML/JSON: {exc}"]) from exc
    if not isinstance(data, dict):
        raise ProfileError(["profile must be a mapping of setting names to values"])
    try:
        return Profile.model_validate(data)
    except ValidationError as exc:
        problems = []
        for err in exc.errors():
            loc = ".".join(str(x) for x in err["loc"]) or "profile"
            problems.append(f"{loc}: {err['msg']}")
        raise ProfileError(problems) from exc


@dataclass
class StoredProfile:
    name: str
    source: str  # "builtin" or "user"
    text: str

    def profile(self) -> Profile:
        return parse_profile(self.text)


class ProfileStore:
    def __init__(self, user_dir: Optional[Path] = None):
        self.user_dir = user_dir
        if user_dir is not None:
            user_dir.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------ read

    def _builtin(self) -> dict[str, str]:
        out: dict[str, str] = {}
        root = resources.files(__package__).joinpath("profiles")
        for entry in sorted(root.iterdir(), key=lambda e: e.name):
            if entry.name.endswith((".yaml", ".yml")):
                out[entry.name.rsplit(".", 1)[0]] = entry.read_text(encoding="utf-8")
        return out

    def _user(self) -> dict[str, str]:
        out: dict[str, str] = {}
        if self.user_dir and self.user_dir.is_dir():
            for path in sorted(self.user_dir.glob("*.y*ml")):
                if path.suffix in (".yaml", ".yml") and NAME_RE.match(path.stem):
                    out[path.stem] = path.read_text(encoding="utf-8")
        return out

    def list(self) -> list[StoredProfile]:
        merged = {n: StoredProfile(n, "builtin", t) for n, t in self._builtin().items()}
        merged.update({n: StoredProfile(n, "user", t) for n, t in self._user().items()})
        return [merged[k] for k in sorted(merged)]

    def get(self, name: str) -> Optional[StoredProfile]:
        self.check_name(name)
        for item in self.list():
            if item.name == name:
                return item
        return None

    def builtin_examples(self) -> list[StoredProfile]:
        return [StoredProfile(n, "builtin", t) for n, t in self._builtin().items()]

    # ------------------------------------------------------------------ write

    @staticmethod
    def check_name(name: str) -> None:
        if not NAME_RE.match(name):
            raise ProfileError(
                [f"invalid profile name {name!r}: use 1-64 letters, digits, '_', '-' or '.', starting with a letter or digit"]
            )

    def save(self, name: str, text: str) -> StoredProfile:
        self.check_name(name)
        parse_profile(text)  # validate before anything is written
        if self.user_dir is None:
            raise ProfileError(["server was started without a writable profile directory"])
        path = self.user_dir / f"{name}.yaml"
        tmp = path.with_suffix(".yaml.tmp")
        tmp.write_text(text if text.endswith("\n") else text + "\n", encoding="utf-8")
        os.replace(tmp, path)
        return StoredProfile(name, "user", path.read_text(encoding="utf-8"))

    def delete(self, name: str) -> bool:
        self.check_name(name)
        if self.user_dir is None:
            return False
        path = self.user_dir / f"{name}.yaml"
        if path.is_file():
            path.unlink()
            return True
        return False
