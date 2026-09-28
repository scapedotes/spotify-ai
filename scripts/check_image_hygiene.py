#!/usr/bin/env python3
"""Check the container images this repository builds and runs: pins, and no secrets.

    uv run python scripts/check_image_hygiene.py               # exit 0 = PASS
    uv run python scripts/check_image_hygiene.py --root <dir>  # check another tree
    uv run python scripts/check_image_hygiene.py --print-image-refs
        # prints ``role<TAB>reference`` per FROM: 'final' for the last stage in
        # each Dockerfile (the image that ships), 'builder' for the rest.
        # scripts/image_scan.py scans exactly these references.

The repository artefact required by roadmap item **I-6**; it is run by
``tests/test_image_hygiene.py`` (which points ``--root`` at throwaway fixture
trees to prove each defect class below is actually caught rather than merely
claimed) and it is the first step of ``scripts/image_scan.py``.

Checks, in order:

1. **Pinned base images.** Every ``FROM`` in every ``Dockerfile`` in the tree
   names an immutable digest (``image:tag@sha256:<64 hex>``).  A tag is a moving
   reference: the same Dockerfile builds a different image next month, and the
   image that was scanned is not the image that is deployed.
2. **Pinned service images.** Every ``image:`` in ``docker-compose.yml`` and
   every service ``image:`` in ``.github/workflows/*.yml`` is digest-pinned too
   — the test database and the CI Postgres are base images as well.
3. **Non-root runtime.** Every ``Dockerfile`` sets a ``USER`` that is not root
   (trivy's DS-0002; ``deploy/gcp/Dockerfile`` already did, the root one did not
   until this item, and a scanner that is not wired into the harness would have
   gone on saying so to nobody).
4. **No secrets in the image.** No file a ``Dockerfile`` copies into the image
   carries a credential, and no ``ENV``/``ARG`` line assigns one.  The patterns
   are the credentials this project actually holds — Appwrite, Spotify, the
   database DSN, cloud access keys — plus a quoted-assignment rule with a
   placeholder allowlist, because trivy's own secret rules only cover a handful
   of vendor formats (measured: a trivy secret scan does not fire on an Appwrite
   key).  Findings are printed redacted: this script must never become the leak
   it is looking for.
5. **``.env`` cannot reach a build context.** ``.dockerignore`` excludes it, and
   the WSL build that streams the context over stdin
   (``deploy/gcp/build-local.sh``) excludes it from its tarball — that path
   bypasses ``.dockerignore`` entirely.

Archives and vendored trees are skipped: ``.venv``, ``.git``, ``node_modules``.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

_parser = argparse.ArgumentParser(description=__doc__)
_parser.add_argument(
    "--root",
    default=None,
    help="repository root to check (default: this script's parent's parent). "
    "tests/test_image_hygiene.py points it at a throwaway fixture tree to prove "
    "each defect class is actually caught.",
)
_parser.add_argument(
    "--print-image-refs",
    action="store_true",
    help="print the pinned base-image references (one per line) and exit — "
    "scripts/image_scan.py scans exactly these.",
)
_args, _unknown = _parser.parse_known_args()

ROOT = (
    Path(_args.root).resolve() if _args.root else Path(__file__).resolve().parent.parent
)

#: Directories that are never part of a build context or of this audit.
SKIP_DIRS = {
    ".git",
    ".venv",
    ".venv-bak",
    "node_modules",
    ".ruff_cache",
    ".pytest_cache",
    # This script's own scan output (scripts/image_scan.py writes it).
    ".image-scan",
}

#: A pinned reference: a name, a tag, and an immutable digest.
PINNED = re.compile(r"^[^\s@]+@sha256:[0-9a-f]{64}$")
_FROM = re.compile(r"^FROM\s+(?:--\S+\s+)*(\S+)(?:\s+AS\s+(\S+))?\s*$", re.IGNORECASE)
_COPY = re.compile(r"^COPY\s+((?:--\S+\s+)*)(.+?)\s*$", re.IGNORECASE)
_ENV_OR_ARG = re.compile(r"^(?:ENV|ARG)\s+(.+?)\s*$", re.IGNORECASE)
_USER = re.compile(r"^USER\s+(\S+)\s*$", re.IGNORECASE)

#: Credentials whose *shape* this project knows.  Ordered: the first match wins.
SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("appwrite-api-key", re.compile(r"\bstandard_[0-9a-fA-F]{32,}\b")),
    ("google-api-key", re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b")),
    ("aws-access-key-id", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("github-token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{36,}\b")),
    ("slack-token", re.compile(r"\bxox[abprs]-[0-9A-Za-z-]{10,}\b")),
    (
        "private-key-block",
        re.compile(r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |PGP )?PRIVATE KEY-----"),
    ),
    (
        "spotify-client-secret",
        re.compile(
            r"(?i)spotify[_\-]?client[_\-]?secret['\"]?\s*[:=]\s*['\"]?[0-9a-f]{32}"
        ),
    ),
    (
        "dsn-with-password",
        re.compile(
            r"(?:postgres(?:ql)?|mysql|mongodb)(?:\+\w+)?://[^:/\s@]+:[^@\s]{8,}@"
        ),
    ),
    (
        "quoted-assignment",
        re.compile(
            r"(?i)\b(?:api[_-]?key|secret|token|password|passwd|pwd)"
            r"\s*[:=]\s*['\"]([^'\"\s]{16,})['\"]"
        ),
    ),
)

#: A quoted assignment whose value carries one of these is a placeholder, not a
#: credential: documentation and ``.env.example`` are full of them by design.
PLACEHOLDER_MARKERS = (
    "your-",
    "your_",
    "yourkey",
    "example",
    "placeholder",
    "changeme",
    "change-me",
    "dummy",
    "fake",
    "redacted",
    "local-smoke",
    "test-",
    "test_",
    "-test",
    "_test",
    "xxxx",
    "***",
    "${",
    "{{",
    "todo",
    "fixme",
)

#: Never read more than this from a file in the build context (binaries and
#: datasets are not where credentials live, and the audit must stay fast).
MAX_FILE_BYTES = 2_000_000

failures: list[str] = []


def _iter_files(base: Path):
    """Every regular file under *base*, skipping vendored and VCS trees."""
    if base.is_file():
        yield base
        return
    for path in sorted(base.rglob("*")):
        if any(part in SKIP_DIRS for part in path.parts):
            continue
        if path.is_file():
            yield path


def _read_text(path: Path) -> str | None:
    """File text, or ``None`` when it is a binary or too large to audit."""
    try:
        if path.stat().st_size > MAX_FILE_BYTES:
            return None
        raw = path.read_bytes()
    except OSError:
        return None
    if b"\x00" in raw[:4096]:
        return None
    return raw.decode("utf-8", errors="replace")


def _redact(match: str) -> str:
    """First characters of a finding, never the whole secret."""
    head = match[:8]
    return f"{head}… ({len(match)} chars, redacted)"


def find_secrets(text: str) -> list[tuple[str, str]]:
    """``(rule, redacted finding)`` for every credential pattern *text* matches."""
    found: list[tuple[str, str]] = []
    for name, pattern in SECRET_PATTERNS:
        for m in pattern.finditer(text):
            hit = m.group(1) if m.groups() else m.group(0)
            if name in {"quoted-assignment", "dsn-with-password"} and _is_placeholder(
                hit
            ):
                continue
            found.append((name, _redact(hit)))
    return found


def _is_placeholder(hit: str) -> bool:
    """Whether a regex hit is a template or a documented placeholder.

    ``f"postgresql://{self.rds_user}:{self.rds_password}@{self.rds_host}"`` is
    how this codebase *builds* a DSN from settings — the password is a
    placeholder in the literal sense, and flagging it would train the reader to
    ignore the check.  A real credential has no braces, no ``your_`` and no
    ``password`` in place of a password.
    """
    lowered = hit.lower()
    if any(
        marker in lowered
        for marker in (*PLACEHOLDER_MARKERS, "{", "password", "passwd", ":pass")
    ):
        return True
    return "<" in hit or "%s" in hit


def logical_lines(text: str) -> list[tuple[int, str]]:
    """``(first physical line number, instruction)`` for each Dockerfile instruction.

    A Dockerfile instruction is a *logical* line: a trailing backslash continues
    it.  Joining the continuations is not cosmetic — ``deploy/gcp/Dockerfile``
    carries ``RUN uv run python -c "from fastembed import TextEmbedding; …"``, and
    a line-by-line reader sees an instruction called ``FROM fastembed`` there.
    """
    joined: list[tuple[int, str]] = []
    pending: list[str] = []
    start = 0
    for lineno, raw in enumerate(text.splitlines(), 1):
        if not pending:
            start = lineno
        stripped = raw.rstrip()
        continuation = stripped.endswith("\\")
        pending.append(stripped[:-1] if continuation else stripped)
        if not continuation:
            joined.append((start, " ".join(part.strip() for part in pending).strip()))
            pending = []
    if pending:
        joined.append((start, " ".join(part.strip() for part in pending).strip()))
    return joined


def iter_dockerfiles(root: Path) -> list[Path]:
    """Every ``Dockerfile`` in the tree, in a stable order."""
    found = [
        p
        for p in root.rglob("Dockerfile*")
        if not any(part in SKIP_DIRS for part in p.parts) and p.is_file()
    ]
    return sorted(found)


def image_refs_with_roles(root: Path) -> list[tuple[str, str]]:
    """``(role, reference)`` for every ``FROM`` — ``final`` for the shipped stage.

    The *last* stage in a Dockerfile is the image Docker builds by default, so
    that is the one that ships; every earlier stage exists only to build it and
    its layers are discarded.  ``scripts/image_scan.py`` gates on the final
    stages, because a CRITICAL in a discarded builder layer cannot reach the
    deployed service — but it still counts and reports them.
    """
    found: list[tuple[str, str]] = []
    for dockerfile in iter_dockerfiles(root):
        stages = [
            m.group(1)
            for _lineno, line in logical_lines(dockerfile.read_text())
            if (m := _FROM.match(line))
        ]
        found.extend(
            ("final" if index == len(stages) - 1 else "builder", ref)
            for index, ref in enumerate(stages)
        )
    return found


def image_refs(root: Path) -> list[str]:
    """The pinned ``FROM`` references, in first-seen order, without duplicates."""
    refs: list[str] = []
    for _role, ref in image_refs_with_roles(root):
        if ref not in refs:
            refs.append(ref)
    return refs


def copy_sources(line: str) -> list[str] | None:
    """The context paths a ``COPY`` line takes, or ``None`` for stage copies."""
    m = _COPY.match(line)
    if not m:
        return None
    flags, rest = m.group(1), m.group(2)
    if "--from=" in flags:
        return None  # another build stage, not the build context
    parts = [p for p in rest.split() if not p.startswith("--")]
    return parts[:-1] if len(parts) > 1 else []


def check_dockerfile_pins(root: Path, dockerfile: Path) -> None:
    rel = dockerfile.relative_to(root).as_posix()
    for lineno, line in logical_lines(dockerfile.read_text()):
        if not line.upper().startswith("FROM"):
            continue
        m = _FROM.match(line)
        if not m:
            failures.append(f"{rel}:{lineno}: unparsable FROM line: {line[:60]}")
            continue
        if not PINNED.match(m.group(1)):
            failures.append(
                f"{rel}:{lineno}: base image is not digest-pinned: {m.group(1)} "
                "— use image:tag@sha256:<digest>"
            )


def check_dockerfile_user(root: Path, dockerfile: Path) -> None:
    rel = dockerfile.relative_to(root).as_posix()
    users = [
        m.group(1)
        for _lineno, line in logical_lines(dockerfile.read_text())
        if (m := _USER.match(line))
    ]
    if not users:
        failures.append(
            f"{rel}: no USER line — the image would run as root (trivy DS-0002)"
        )
        return
    if not any(u.split(":")[0] not in {"root", "0"} for u in users):
        failures.append(f"{rel}: every USER line is root: {users}")


def check_dockerfile_secrets(root: Path, dockerfile: Path) -> None:
    rel = dockerfile.relative_to(root).as_posix()
    for lineno, line in logical_lines(dockerfile.read_text()):
        if _ENV_OR_ARG.match(line):
            for rule, hit in find_secrets(line):
                failures.append(f"{rel}:{lineno}: {rule} in an ENV/ARG line: {hit}")
        for source in copy_sources(line) or []:
            base = root / source
            if not base.exists():
                failures.append(
                    f"{rel}:{lineno}: COPY source {source!r} does not exist in the "
                    "build context"
                )
                continue
            for path in _iter_files(base):
                text = _read_text(path)
                if text is None:
                    continue
                for rule, hit in find_secrets(text):
                    where = path.relative_to(root).as_posix()
                    failures.append(
                        f"{where}: {rule} in a file copied into the image: {hit}"
                    )


def check_service_images(root: Path) -> int:
    """Digest-pin every image a compose file or a workflow teaches Docker to run."""
    checked = 0
    candidates = [
        root / "docker-compose.yml",
        *sorted(root.glob(".github/workflows/*.yml")),
    ]
    for path in candidates:
        if not path.exists():
            continue
        rel = path.relative_to(root).as_posix()
        for lineno, raw in enumerate(path.read_text().splitlines(), 1):
            m = re.match(r"\s*(?:-\s*)?image:\s*(\S+)\s*$", raw)
            if not m:
                continue
            ref = m.group(1).strip("'\"")
            checked += 1
            if not PINNED.match(ref):
                failures.append(
                    f"{rel}:{lineno}: service image is not digest-pinned: {ref}"
                )
    return checked


def check_build_context_excludes_env(root: Path) -> None:
    ignore = root / ".dockerignore"
    if not ignore.exists():
        failures.append(".dockerignore is missing: nothing keeps .env out of a context")
    elif ".env" not in {line.strip() for line in ignore.read_text().splitlines()}:
        failures.append(".dockerignore does not exclude .env")

    streamed = root / "deploy" / "gcp" / "build-local.sh"
    if streamed.exists() and "--exclude=./.env" not in streamed.read_text():
        failures.append(
            "deploy/gcp/build-local.sh streams the build context with tar and does "
            "not exclude ./.env — the tar path bypasses .dockerignore"
        )


def main() -> int:
    if _args.print_image_refs:
        # ``role<TAB>reference``: scripts/image_scan.py gates on the 'final'
        # stages (what ships) and reports the 'builder' ones.
        for role, ref in image_refs_with_roles(ROOT):
            print(f"{role}\t{ref}")
        return 0

    dockerfiles = iter_dockerfiles(ROOT)
    print(f"Dockerfiles found: {len(dockerfiles)}")
    for dockerfile in dockerfiles:
        print(f"  {dockerfile.relative_to(ROOT).as_posix()}")

    for dockerfile in dockerfiles:
        check_dockerfile_pins(ROOT, dockerfile)
        check_dockerfile_user(ROOT, dockerfile)
        check_dockerfile_secrets(ROOT, dockerfile)

    pinned_refs = image_refs(ROOT)
    print(f"base-image references: {len(pinned_refs)}")
    for ref in pinned_refs:
        print(f"  {ref}")

    checked = check_service_images(ROOT)
    print(f"service images checked for a digest: {checked}")

    check_build_context_excludes_env(ROOT)
    print("build context excludes .env: checked")

    print()
    if failures:
        print(f"RESULT: FAIL — {len(failures)} finding(s)")
        for f in failures:
            print(f"  {f}")
        return 1
    print("RESULT: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
