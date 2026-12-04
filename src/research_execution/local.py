"""Synchronous execution in a fresh local working directory."""
from __future__ import annotations

import shutil
import stat
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Mapping

from research_snapshot import Snapshot
from research_storage import StorageRegistry
from .task import Task, Resources, Source, relative_path, overlaps


@dataclass(frozen=True)
class RunResult:
    name: str
    directory: Path
    cwd: Path
    command: tuple[str, ...]
    inputs: Mapping[str, Path]
    outputs: Mapping[str, Path]
    stdout: Path
    stderr: Path
    exit_code: int
    missing_outputs: tuple[str, ...]

    @property
    def ok(self) -> bool:
        return self.exit_code == 0 and not self.missing_outputs


def _kind(path: Path) -> str:
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400):
        raise ValueError(f"Links are not supported as sources: {path}")
    if stat.S_ISREG(info.st_mode):
        return "file"
    if stat.S_ISDIR(info.st_mode):
        return "dir"
    raise ValueError(f"Not a regular file or directory: {path}")


def _checked(root: Path, rel: str) -> Path:
    path = root
    for part in Path(rel).parts:
        path = path / part
        _kind(path)
    return path


class LocalExecutor:
    def __init__(self, *, project_root: str | Path = ".", run_root: str | Path = "runs",
                 storage: StorageRegistry | None = None, host: str = "local",
                 executables: Mapping[str, str | Path] | None = None):
        self.project_root = Path(project_root).expanduser().resolve(strict=True)
        if not self.project_root.is_dir():
            raise NotADirectoryError(self.project_root)
        self.run_root = (self.project_root / Path(run_root).expanduser()).resolve()
        self.storage = storage
        self.host = host
        self.executables = {"python": sys.executable}
        for key, path in (executables or {}).items():
            self.executables[key] = str(path)

    def _root(self, value: Source) -> Path:
        if isinstance(value, Snapshot):
            if value.mode == "reference" and self.storage is not None:
                p = Path(self.storage.resolve(value, host=self.host)).expanduser()
                if not p.is_absolute():
                    raise ValueError(f"Registry location is not local: {p}")
            else:
                p = value.files_root
            if not p.is_absolute():
                raise ValueError(f"Snapshot root is not local: {p}")
            p = p.resolve(strict=True)
            if not p.is_dir():
                raise NotADirectoryError(p)
            return p
        return (self.project_root / Path(value).expanduser()).resolve(strict=True)

    def _source_plan(self, task: Task, directory: Path) -> dict[str, tuple[str, Path]]:
        plan: dict[str, tuple[str, Path]] = {}
        def add(rel: str, kind: str, path: Path):
            rel = relative_path(rel)
            key = rel.casefold()
            if key in plan:
                raise ValueError(f"Source path collision: {rel}")
            plan[key] = (kind, path)
            names[key] = rel
        names: dict[str, str] = {}
        def walk(path: Path, rel: str):
            kind = _kind(path)
            if kind == "dir" and directory.is_relative_to(path):
                raise ValueError(f"Source directory contains the run directory: {path}")
            add(rel, kind, path)
            if kind == "dir":
                for child in sorted(path.iterdir()):
                    walk(child, rel + "/" + child.name)
        for item in task.sources:
            if isinstance(item, Snapshot):
                root = self._root(item)
                for record in item.files:
                    rel = relative_path(record.path)
                    path = _checked(root, rel)
                    if _kind(path) != "file":
                        raise ValueError(f"Snapshot source is not a regular file: {path}")
                    add(rel, "file", path)
            else:
                raw = self.project_root / Path(item).expanduser()
                # Do not resolve away a source symlink. Reject explicit '..'.
                if ".." in raw.parts or not raw.is_relative_to(self.project_root):
                    raise ValueError(f"Source must be inside project_root: {raw}")
                rel = relative_path(raw.relative_to(self.project_root))
                walk(_checked(self.project_root, rel), rel)
        for key, (kind, _) in plan.items():
            for parent in Path(key).parents:
                if parent.as_posix() in plan and plan[parent.as_posix()][0] == "file":
                    raise ValueError(f"Source file/directory collision: {names[key]}")
            for output in task.outputs.values():
                # Allow writing under a staged source directory, but not replacing it
                # or any staged source file.
                if kind == "file" and overlaps(names[key], output) or kind == "dir" and (key == output.casefold() or key.startswith(output.casefold() + "/")):
                    raise ValueError(f"Output overlaps staged source: {output}")
        return {names[key]: value for key, value in plan.items()}

    def run(self, task: Task, *, resources: Resources | None = None) -> RunResult:
        """Run without a shell. Resources are validated but not enforced locally.

        Nonzero exit returns a result; preparation/launch errors raise. Run directories
        are never overwritten and are retained on failure for inspection.
        """
        if not isinstance(task, Task):
            raise TypeError("task must be a Task")
        if resources is not None and not isinstance(resources, Resources):
            raise TypeError("resources must be Resources")
        directory = self.run_root / task.name
        if directory.exists() or directory.is_symlink():
            raise FileExistsError(directory)
        plan = self._source_plan(task, directory)
        inputs = {k: self._root(v) for k, v in task.inputs.items()}
        cwd = directory / "work"
        outputs = {k: cwd / v for k, v in task.outputs.items()}
        command = task.resolve_command(inputs={k: str(p) for k, p in inputs.items()},
                                       outputs={k: str(p) for k, p in outputs.items()},
                                       executables=self.executables)
        directory.mkdir(parents=True, exist_ok=False)
        cwd.mkdir()
        for rel, (kind, path) in sorted(plan.items()):
            dest = cwd / rel
            if kind == "dir":
                dest.mkdir(parents=True, exist_ok=True)
            else:
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(path, dest)
        for p in outputs.values():
            p.parent.mkdir(parents=True, exist_ok=True)
        stdout, stderr = directory / "stdout.log", directory / "stderr.log"
        with stdout.open("wb") as out, stderr.open("wb") as err:
            proc = subprocess.run(command, cwd=cwd, stdout=out, stderr=err, check=False)
        missing = tuple(k for k, p in outputs.items() if not p.exists())
        return RunResult(task.name, directory, cwd, command, MappingProxyType(inputs),
                         MappingProxyType(outputs), stdout, stderr, proc.returncode, missing)
