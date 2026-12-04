"""Task definitions independent of the execution host."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from types import MappingProxyType
from typing import Mapping, Sequence

from research_snapshot import Snapshot

Source = Snapshot | str | Path
_LABEL = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")
_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*\Z")
_PLACEHOLDER = re.compile(r"\{(inputs|outputs)\.([^{}]*)\}")
_CAPACITY = re.compile(r"[1-9][0-9]*\s*(?:KB|MB|GB|TB)\Z", re.IGNORECASE)


def relative_path(value: str | Path) -> str:
    s = value.as_posix() if isinstance(value, Path) else value
    if not isinstance(s, str) or not s or any(c in s for c in "\\:\x00"):
        raise ValueError(f"Invalid relative path: {s!r}")
    p = PurePosixPath(s)
    if p.is_absolute() or ".." in p.parts or p.as_posix() == ".":
        raise ValueError(f"Invalid relative path: {s!r}")
    return p.as_posix()


def _sequence(value, name):
    if isinstance(value, (str, bytes, Path)) or not isinstance(value, Sequence):
        raise TypeError(f"{name} must be a sequence")
    return tuple(value)


def _source(value):
    if not isinstance(value, (Snapshot, str, Path)):
        raise TypeError("Sources and inputs must be Snapshot, str or Path")
    if isinstance(value, str) and (not value or "\x00" in value):
        raise ValueError("Invalid source/input path")
    return value


def _mapping(value, name, normalize):
    if not isinstance(value, Mapping):
        raise TypeError(f"{name} must be a mapping")
    out = {}
    for key, item in value.items():
        if not isinstance(key, str) or not _LABEL.fullmatch(key):
            raise ValueError(f"Invalid {name} label: {key!r}")
        out[key] = normalize(item)
    return MappingProxyType(out)


def overlaps(a: str, b: str) -> bool:
    # Conservative on case-insensitive filesystems, and portable to Windows.
    a, b = a.casefold(), b.casefold()
    return a == b or a.startswith(b + "/") or b.startswith(a + "/")


@dataclass(frozen=True)
class Task:
    name: str
    command: Sequence[str]
    sources: Sequence[Source] = ()
    inputs: Mapping[str, Source] = field(default_factory=dict)
    outputs: Mapping[str, str | Path] = field(default_factory=dict)

    def __post_init__(self):
        if not isinstance(self.name, str) or not _NAME.fullmatch(self.name) or self.name.endswith("."):
            raise ValueError("Task name must be a portable directory name (letters, digits, _, -, .)")
        if self.name.split('.')[0].upper() in {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1,10)), *(f"LPT{i}" for i in range(1,10))}:
            raise ValueError("Reserved task name")
        command = _sequence(self.command, "command")
        if not command or any(not isinstance(a, str) or "\x00" in a for a in command) or not command[0].strip():
            raise ValueError("command must contain an executable and string arguments")
        sources = tuple(_source(s) for s in _sequence(self.sources, "sources"))
        inputs = _mapping(self.inputs, "inputs", _source)
        outputs = _mapping(self.outputs, "outputs", relative_path)
        paths = list(outputs.values())
        for i, a in enumerate(paths):
            if any(overlaps(a, b) for b in paths[i+1:]):
                raise ValueError(f"Overlapping outputs: {a}")
        for arg in command:
            for kind, key in _PLACEHOLDER.findall(arg):
                if key not in (inputs if kind == "inputs" else outputs):
                    raise ValueError(f"Unknown placeholder: {{{kind}.{key}}}")
        object.__setattr__(self, "command", command)
        object.__setattr__(self, "sources", sources)
        object.__setattr__(self, "inputs", inputs)
        object.__setattr__(self, "outputs", outputs)

    def resolve_command(self, *, inputs: Mapping[str, str], outputs: Mapping[str, str],
                        executables: Mapping[str, str] | None = None) -> tuple[str, ...]:
        """Substitute only named paths; other braces are ordinary argument text."""
        def replace(match):
            kind, key = match.groups()
            return (inputs if kind == "inputs" else outputs)[key]
        result = [_PLACEHOLDER.sub(replace, arg) for arg in self.command]
        result[0] = (executables or {}).get(result[0], result[0])
        return tuple(result)


@dataclass(frozen=True)
class Resources:
    cpus: int = 1
    memory: str | None = None
    disk: str | None = None

    def __post_init__(self):
        if type(self.cpus) is not int or self.cpus < 1:
            raise ValueError("cpus must be a positive integer")
        for name in ("memory", "disk"):
            value = getattr(self, name)
            if value is not None:
                if not isinstance(value, str) or not _CAPACITY.fullmatch(value):
                    raise ValueError(f"{name} must be a positive integer with KB, MB, GB or TB, e.g. '14GB'")
                object.__setattr__(self, name, value.upper().replace(" ", "").replace("\t", ""))
