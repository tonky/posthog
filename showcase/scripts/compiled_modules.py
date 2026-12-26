# ruff: noqa: T201
"""PostHog's own modules, compiled once and handed to every backend test job.

A fresh checkout has no compiled files, so each test process would compile the ~8,000 PostHog
modules it loads. `test_db:template` packs them next to the database snapshot, and
`run_sharded_pytest.py` unpacks them before its first test process starts.

Every file is `checked-hash`: Python compares it with the source's content. A module that changed
since the pack was made is compiled again as before, so an old pack costs time and nothing else.

    compiled_modules.py pack <archive>      (needs the project's Python and its services' settings)
"""

from __future__ import annotations

import os
import sys
import fcntl
import tarfile
import tempfile
import importlib
import py_compile
from collections.abc import Iterable, Iterator
from pathlib import Path, PurePosixPath

# Not compressed here: enact compresses the template when it stores it.
ARCHIVE_NAME = "compiled-modules.tar"
TEMPLATES = Path(".enact/state/pg-templates/v3")
# What nearly every backend test process loads: the URL table with its views, and the test base.
ROOTS = ("posthog.urls", "posthog.test.base")
NOT_OURS = frozenset({".venv", "node_modules", ".enact"})


def repo_sources(files: Iterable[str | None], root: Path) -> list[Path]:
    """The checkout's own `.py` files among `files`, relative to `root`."""
    found = set()
    for name in files:
        if not name or not name.endswith(".py"):
            continue
        try:
            relative = Path(name).relative_to(root)
        except ValueError:
            continue
        if not NOT_OURS.intersection(relative.parts):
            found.add(relative)
    return sorted(found)


def cached_name(source: Path) -> str:
    """Where Python looks for `source`'s compiled file, whatever `PYTHONPYCACHEPREFIX` says."""
    return str(source.parent / "__pycache__" / f"{source.stem}.{sys.implementation.cache_tag}.pyc")


def pack(sources: Iterable[Path], root: Path, archive: Path) -> int:
    """Compile `sources` into `archive`; a file that doesn't compile is left out."""
    count = 0
    with tempfile.TemporaryDirectory(dir=archive.parent) as staging:
        partial = Path(staging) / ARCHIVE_NAME
        compiled = Path(staging) / "module.pyc"
        with tarfile.open(partial, "w:") as tar:
            for source in sources:
                try:
                    py_compile.compile(
                        str(root / source),
                        cfile=str(compiled),
                        dfile=str(source),
                        doraise=True,
                        invalidation_mode=py_compile.PycInvalidationMode.CHECKED_HASH,
                    )
                except (OSError, py_compile.PyCompileError):
                    continue
                tar.add(compiled, arcname=cached_name(source))
                count += 1
        partial.replace(archive)
    return count


def _wanted(tar: tarfile.TarFile, root: Path) -> Iterator[tuple[tarfile.TarInfo, Path]]:
    for member in tar:
        path = PurePosixPath(member.name)
        inside = not path.is_absolute() and ".." not in path.parts
        if not (member.isfile() and inside and path.parent.name == "__pycache__" and path.suffix == ".pyc"):
            continue
        target = root / path
        # A module's folder may be missing in a sparse checkout; a compiled file already there wins.
        if target.parent.parent.is_dir() and not target.exists():
            yield member, target


def unpack(archive: Path, root: Path) -> int:
    """Put `archive`'s files into the checkout. Each appears whole or not at all."""
    count = 0
    with tarfile.open(archive, "r:") as tar:
        for member, target in _wanted(tar, root):
            content = tar.extractfile(member)
            if content is None:
                continue
            target.parent.mkdir(exist_ok=True)
            partial = target.with_name(f"{target.name}.{os.getpid()}")
            partial.write_bytes(content.read())
            partial.replace(target)
            count += 1
    return count


def install(root: Path) -> int | None:
    """Unpack the template's archive once per checkout; `None` when there is nothing to do."""
    archives = list((root / TEMPLATES).glob(f"*/{ARCHIVE_NAME}"))
    if not archives:
        return None
    archive = max(archives, key=lambda path: path.stat().st_mtime_ns)
    stat = archive.stat()
    stamp = f"{archive.parent.name} {stat.st_size} {stat.st_mtime_ns}"
    marker = root / ".enact" / "state" / "compiled-modules"
    marker.parent.mkdir(parents=True, exist_ok=True)
    with open(marker.with_suffix(".lock"), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if marker.is_file() and marker.read_text() == stamp:
            return None
        count = unpack(archive, root)
        marker.write_text(stamp)
    return count


def main(argv: list[str]) -> int:
    if len(argv) != 2 or argv[0] != "pack":
        print(__doc__, file=sys.stderr)
        return 2
    root = Path.cwd()
    sys.path.insert(0, str(root))
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "posthog.settings")
    importlib.import_module("django").setup()
    for name in ROOTS:
        importlib.import_module(name)
    sources = repo_sources([getattr(m, "__file__", None) for m in list(sys.modules.values())], root)
    count = pack(sources, root, Path(argv[1]).resolve())
    print(f"compiled_modules: packed {count} of {len(sources)} modules", file=sys.stderr)
    return 0 if count else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
