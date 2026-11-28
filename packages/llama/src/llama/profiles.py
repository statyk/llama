import tomllib
from pathlib import Path

import tomli_w
from pydantic import BaseModel, ValidationError

from llama.errors import LlamaError
from llama.models import Criteria
from llama.workspace import atomic_write_text


# Top-level keys from retired features: dropped silently on load.
_LEGACY_PROFILE_KEYS = frozenset({"voice"})


class ProfileError(LlamaError):
    """A profile file is missing, unparseable, or fails validation."""


class Profile(BaseModel):
    name: str
    criteria: Criteria
    count: int = 1
    human_gate: bool = False


def validation_message(exc: ValidationError) -> str:
    """One line per pydantic error (no multi-line dump, no docs URL)."""
    lines = []
    for err in exc.errors():
        msg = str(err.get("msg", "invalid")).removeprefix("Value error, ")
        loc = ".".join(str(x) for x in err.get("loc", ()) if x != "criteria")
        lines.append(f"{loc}: {msg}" if loc else msg)
    return "; ".join(lines) or "invalid profile"


def save_profile(root: Path, profile: Profile) -> Path:
    path = root / "profiles" / f"{profile.name}.toml"
    # model_copy skips validation, so re-check before touching the file.
    try:
        Profile.model_validate(profile.model_dump())
    except ValidationError as exc:
        raise ProfileError(f"refusing to save profile {profile.name!r}: {validation_message(exc)}") from exc
    # TOML has no null: drop None fields; Criteria defaults restore them on load
    atomic_write_text(path, tomli_w.dumps(profile.model_dump(mode="json", exclude_none=True)))
    return path


def load_profile(root: Path, name: str) -> Profile:
    path = root / "profiles" / f"{name}.toml"
    if not path.exists():
        raise ProfileError(f"no profile {name!r}: {path} does not exist")
    try:
        data = tomllib.loads(path.read_text())
    except tomllib.TOMLDecodeError as exc:
        raise ProfileError(f"invalid profile at {path}: {exc}") from exc
    for k in _LEGACY_PROFILE_KEYS:
        data.pop(k, None)
    for k in data:
        if k not in Profile.model_fields:
            raise ProfileError(f"invalid profile at {path}: unknown key {k!r}")
    if isinstance(data.get("criteria"), dict):
        for k in data["criteria"]:
            if k not in Criteria.model_fields:
                raise ProfileError(f"invalid profile at {path}: unknown key 'criteria.{k}'")
    try:
        return Profile.model_validate(data)
    except ValidationError as exc:
        raise ProfileError(f"invalid profile at {path}: {validation_message(exc)}") from exc


def delete_profile(root: Path, name: str) -> Path:
    path = root / "profiles" / f"{name}.toml"
    if not path.exists():
        raise ProfileError(f"no profile {name!r}: {path} does not exist")
    path.unlink()
    return path


def list_profiles(root: Path) -> list[tuple[str, Profile | str]]:
    """(name, Profile | error-string) for each profiles/*.toml, sorted by name."""
    d = root / "profiles"
    out = []
    for p in sorted(d.glob("*.toml")) if d.is_dir() else []:
        try:
            out.append((p.stem, load_profile(root, p.stem)))
        except ProfileError as exc:
            out.append((p.stem, str(exc)))
    return out
