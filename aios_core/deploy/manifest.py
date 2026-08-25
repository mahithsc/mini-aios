"""Cloud deployment artifact manifest and local safety validation."""

from __future__ import annotations

import hashlib
import json
import re
from enum import StrEnum
from pathlib import Path, PurePosixPath
from typing import Annotated

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_serializer,
    model_validator,
)

MANIFEST_NAME = "aios.deploy.yaml"

_ENV_NAME = r"^[A-Za-z_][A-Za-z0-9_]*$"
_REFERENCE = r"^[A-Za-z][A-Za-z0-9_.:/-]*$"
_EXTENSION = r"^[a-z][a-z0-9_]*$"
_DATABASE_IDENTIFIER = r"^[a-z][a-z0-9_]*$"
_WRITER_CAPABILITY = r"^[a-z][a-z0-9_]{2,127}$"
_IGNORED_PARTS = {
    ".git",
    ".pytest_cache",
    ".ruff_cache",
    ".venv",
    "__pycache__",
    "node_modules",
}
_IGNORED_RUNTIME_FILES = {
    "aios.db",
    "aios.db-shm",
    "aios.db-wal",
    "crons.db",
    "crons.db-shm",
    "crons.db-wal",
}
_IGNORED_ROOT_FILES = {"HISTORY.md"}
_IGNORED_ROOT_DIRECTORIES = {".aios"}
_SAFE_ENV_TEMPLATES = {".env.example", ".env.sample", ".env.template"}
_FORBIDDEN_SUFFIXES = {".key", ".p12", ".pem", ".pfx"}
_SECRET_SCAN_CHUNK_BYTES = 1024 * 1024
_SECRET_SCAN_OVERLAP_BYTES = 4096
_HIGH_CONFIDENCE_SECRET_PATTERNS = (
    re.compile(rb"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"),
    re.compile(rb"\bAKIA[A-Z0-9]{16}\b"),
    re.compile(rb"\bgh[pousr]_[A-Za-z0-9]{30,}\b"),
    re.compile(rb"\bsk_live_[A-Za-z0-9]{16,}\b"),
    re.compile(rb"\bsk-proj-[A-Za-z0-9_-]{20,}\b"),
    re.compile(rb"\bsb_secret_[A-Za-z0-9_-]{20,}\b"),
    re.compile(rb"\bdop_v1_[A-Fa-f0-9]{40,}\b"),
    re.compile(rb"\bcfat_[A-Za-z0-9_-]{20,}\b"),
    re.compile(rb"\bvcp_[A-Za-z0-9_-]{20,}\b"),
    re.compile(
        rb"\b(?:postgres(?:ql)?|mysql|mariadb|mongodb(?:\+srv)?|redis|rediss)"
        rb"://[^/\s:@]+:[^@\s/]+@"
    ),
)
_ENV_ASSIGNMENT = re.compile(rb"^[A-Za-z_][A-Za-z0-9_]*\s*=\s*(.*?)\s*$")


class ManifestValidationError(ValueError):
    """The local app artifact does not satisfy the cloud deploy contract."""


class SecretExposure(StrEnum):
    RUNTIME = "runtime"
    BUILD = "build"


class SecretBinding(BaseModel):
    model_config = ConfigDict(extra="forbid")

    env: str = Field(pattern=_ENV_NAME)
    secret_ref: str = Field(pattern=r"^sec_[A-Za-z0-9]+$")
    exposure: SecretExposure = SecretExposure.RUNTIME


class PublicConfigBinding(BaseModel):
    model_config = ConfigDict(extra="forbid")

    env: str = Field(pattern=_ENV_NAME)
    config_ref: str = Field(pattern=_REFERENCE)


class DatabaseComponent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    migrations: str = "database/migrations"
    required_extensions: list[str] = Field(default_factory=list)

    @field_validator("migrations")
    @classmethod
    def validate_migrations_path(cls, value: str) -> str:
        return _relative_path(value)

    @field_validator("required_extensions")
    @classmethod
    def validate_extensions(cls, values: list[str]) -> list[str]:
        normalized = sorted(set(values))
        if any(not re.fullmatch(_EXTENSION, value) for value in normalized):
            raise ValueError("Extension names must be lowercase Postgres identifiers")
        return normalized


class BackfillCursorType(StrEnum):
    UUID = "uuid"
    INTEGER = "integer"
    BIGINT = "bigint"


class BackfillReconcileCondition(StrEnum):
    DIFFERS = "differs"


class DatabaseCompatibility(BaseModel):
    model_config = ConfigDict(extra="forbid")

    min_generation: Annotated[int, Field(strict=True, ge=1)]
    max_generation: Annotated[int, Field(strict=True, ge=1)]

    @model_validator(mode="after")
    def validate_range(self) -> DatabaseCompatibility:
        if self.min_generation > self.max_generation:
            raise ValueError("min_generation cannot exceed max_generation")
        return self

    def accepts(self, generation: int) -> bool:
        return self.min_generation <= generation <= self.max_generation


class BackfillCursor(BaseModel):
    model_config = ConfigDict(extra="forbid")

    column: str = Field(pattern=_DATABASE_IDENTIFIER)
    type: BackfillCursorType


class BackfillAssignment(BaseModel):
    model_config = ConfigDict(extra="forbid")

    copy_from: str = Field(pattern=_DATABASE_IDENTIFIER)


class BackfillReconcile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    authoritative_column: str = Field(pattern=_DATABASE_IDENTIFIER)
    target_column: str = Field(pattern=_DATABASE_IDENTIFIER)
    condition: BackfillReconcileCondition


class BackfillDefinition(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=r"^[a-z][a-z0-9_]{2,127}$")
    table: str = Field(pattern=_DATABASE_IDENTIFIER)
    cursor: BackfillCursor
    assignments: dict[
        Annotated[str, Field(pattern=_DATABASE_IDENTIFIER)], BackfillAssignment
    ] = Field(min_length=1, max_length=32)
    reconcile: BackfillReconcile
    required_writer_capability: str = Field(pattern=_WRITER_CAPABILITY)
    required_database_generation: Annotated[int | None, Field(strict=True, ge=1)] = None
    batch_size: Annotated[int, Field(strict=True, ge=1, le=10_000)] = 500

    @model_validator(mode="after")
    def validate_reconciliation(self) -> BackfillDefinition:
        target = self.reconcile.target_column
        assignment = self.assignments.get(target)
        if assignment is None:
            raise ValueError("reconcile.target_column must be assigned by the backfill")
        if assignment.copy_from != self.reconcile.authoritative_column:
            raise ValueError(
                "The reconciled target must copy from authoritative_column"
            )
        return self


class ContractRequirements(BaseModel):
    model_config = ConfigDict(extra="forbid")

    completed_backfills: list[str] = Field(min_length=1)
    required_writer_capabilities: list[str] = Field(min_length=1)
    forbidden_writer_capabilities: list[str] = Field(min_length=1)

    @field_validator("completed_backfills")
    @classmethod
    def validate_backfill_ids(cls, values: list[str]) -> list[str]:
        normalized = sorted(set(values))
        if any(not re.fullmatch(r"^[a-z][a-z0-9_]{2,127}$", value) for value in normalized):
            raise ValueError("Contract backfill IDs must be lowercase identifiers")
        return normalized

    @field_validator(
        "required_writer_capabilities", "forbidden_writer_capabilities"
    )
    @classmethod
    def validate_capabilities(cls, values: list[str]) -> list[str]:
        normalized = sorted(set(values))
        if any(not re.fullmatch(_WRITER_CAPABILITY, value) for value in normalized):
            raise ValueError("Contract capabilities must be lowercase identifiers")
        return normalized

    @model_validator(mode="after")
    def disjoint_capabilities(self) -> ContractRequirements:
        overlap = set(self.required_writer_capabilities) & set(
            self.forbidden_writer_capabilities
        )
        if overlap:
            raise ValueError("A contract capability cannot be required and forbidden")
        return self


class DatabaseChangeSet(BaseModel):
    """Manifest-v2 database operations for one compatibility generation."""

    model_config = ConfigDict(extra="forbid")

    target_compatibility_generation: Annotated[int, Field(strict=True, ge=1)]
    expand_migrations: str | None = None
    backfills: list[BackfillDefinition] = Field(default_factory=list)
    contract_migrations: str | None = None
    contract_requirements: ContractRequirements | None = None
    required_extensions: list[str] = Field(default_factory=list)

    @field_validator("expand_migrations", "contract_migrations")
    @classmethod
    def validate_optional_migration_path(cls, value: str | None) -> str | None:
        return _relative_path(value) if value is not None else None

    @field_validator("required_extensions")
    @classmethod
    def validate_extensions(cls, values: list[str]) -> list[str]:
        normalized = sorted(set(values))
        if any(not re.fullmatch(_EXTENSION, value) for value in normalized):
            raise ValueError("Extension names must be lowercase Postgres identifiers")
        return normalized

    @model_validator(mode="after")
    def validate_change_set(self) -> DatabaseChangeSet:
        if self.contract_migrations is not None and (
            self.expand_migrations is not None
            or self.backfills
            or self.required_extensions
        ):
            raise ValueError(
                "Contract migrations cannot be mixed with expand work, backfills, "
                "or extension changes"
            )
        if self.contract_migrations is not None and self.contract_requirements is None:
            raise ValueError("Contract migrations require automatic gate declarations")
        if self.contract_migrations is None and self.contract_requirements is not None:
            raise ValueError("Contract requirements are valid only for contract migrations")
        if len({backfill.id for backfill in self.backfills}) != len(self.backfills):
            raise ValueError("Backfill IDs must be unique within a release")
        if not (
            self.expand_migrations is not None
            or self.backfills
            or self.contract_migrations is not None
            or self.required_extensions
        ):
            raise ValueError("Manifest-v2 database change set cannot be empty")
        for backfill in self.backfills:
            required_generation = backfill.required_database_generation
            if (
                required_generation is not None
                and required_generation != self.target_compatibility_generation
            ):
                raise ValueError(
                    "Backfill generation must match the target compatibility generation"
                )
        return self


class ServerComponent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: str = "server"
    dockerfile: str = "server/Dockerfile"
    health_path: str = "/health"
    secrets: list[SecretBinding] = Field(default_factory=list)
    database_compatibility: DatabaseCompatibility | None = None
    writer_capabilities: list[str] = Field(default_factory=list)

    @field_validator("source", "dockerfile")
    @classmethod
    def validate_paths(cls, value: str) -> str:
        return _relative_path(value)

    @field_validator("health_path")
    @classmethod
    def validate_health_path(cls, value: str) -> str:
        if (
            not value.startswith("/")
            or "?" in value
            or "#" in value
            or len(value) > 2048
            or any(character.isspace() for character in value)
        ):
            raise ValueError("health_path must be an absolute URL path")
        return value

    @model_validator(mode="after")
    def require_runtime_secrets(self) -> ServerComponent:
        if any(binding.exposure == SecretExposure.BUILD for binding in self.secrets):
            raise ValueError("Server secrets must use runtime exposure")
        if any(
            binding.env in {"PORT", "AIOS_DEPLOYMENT_ID"} for binding in self.secrets
        ):
            raise ValueError("Server secret uses a reserved environment name")
        return self

    @field_validator("writer_capabilities")
    @classmethod
    def validate_writer_capabilities(cls, values: list[str]) -> list[str]:
        normalized = sorted(set(values))
        if any(not re.fullmatch(_WRITER_CAPABILITY, value) for value in normalized):
            raise ValueError("Writer capabilities must be lowercase identifiers")
        return normalized

    @model_validator(mode="after")
    def require_compatibility_for_writer_capabilities(self) -> ServerComponent:
        if self.writer_capabilities and self.database_compatibility is None:
            raise ValueError(
                "Server writer capabilities require database_compatibility"
            )
        return self


class FrontendComponent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: str = "frontend"
    secrets: list[SecretBinding] = Field(default_factory=list)
    public_config: list[PublicConfigBinding] = Field(default_factory=list)

    @field_validator("source")
    @classmethod
    def validate_source(cls, value: str) -> str:
        return _relative_path(value)


class DeploymentManifest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: Annotated[int, Field(strict=True)]
    app_id: str = Field(pattern=r"^app_[A-Za-z0-9]+$")
    database: DatabaseComponent | DatabaseChangeSet | None = None
    server: ServerComponent | None = None
    frontend: FrontendComponent | None = None

    @model_serializer(mode="wrap")
    def serialize_versioned_manifest(self, handler):
        data = handler(self)
        if self.version == 1 and isinstance(data.get("server"), dict):
            data["server"].pop("database_compatibility", None)
            data["server"].pop("writer_capabilities", None)
        return data

    @field_validator("version")
    @classmethod
    def validate_version(cls, value: int) -> int:
        if value not in {1, 2}:
            raise ValueError("Only deployment manifest versions 1 and 2 are supported")
        return value

    @model_validator(mode="after")
    def require_component(self) -> DeploymentManifest:
        if self.database is None and self.server is None and self.frontend is None:
            raise ValueError("At least one deployable component is required")
        if self.version == 1:
            if isinstance(self.database, DatabaseChangeSet):
                raise ValueError(
                    "Manifest version 1 requires the legacy database shape"
                )
            if self.server is not None and (
                self.server.database_compatibility is not None
                or self.server.writer_capabilities
            ):
                raise ValueError(
                    "Manifest version 1 cannot declare database compatibility"
                )
            return self

        if self.database is not None and not isinstance(
            self.database, DatabaseChangeSet
        ):
            raise ValueError("Manifest version 2 requires a database change set")
        if isinstance(self.database, DatabaseChangeSet):
            database = self.database
            if database.contract_migrations is not None and (
                self.server is not None or self.frontend is not None
            ):
                raise ValueError("Contract migrations require a database-only release")
            if self.server is not None:
                compatibility = self.server.database_compatibility
                if compatibility is None:
                    raise ValueError(
                        "A version-2 server deployed with database work must declare "
                        "database_compatibility"
                    )
                generation = database.target_compatibility_generation
                if not compatibility.accepts(generation):
                    raise ValueError(
                        "Server compatibility range does not accept the target "
                        "database generation"
                    )
                missing_capabilities = {
                    backfill.required_writer_capability
                    for backfill in database.backfills
                } - set(self.server.writer_capabilities)
                if missing_capabilities:
                    raise ValueError(
                        "Server does not declare required backfill capabilities: "
                        + ", ".join(sorted(missing_capabilities))
                    )
        return self


class ArtifactInventory(BaseModel):
    model_config = ConfigDict(frozen=True)

    sha256: str
    file_count: int
    total_bytes: int


def find_deployment_root(start: str | Path) -> Path | None:
    """Return the nearest ancestor containing an AIOS deployment manifest.

    Codex is often launched in a component directory such as ``app/backend``
    while the artifact manifest intentionally lives at ``app``.  Deployment
    tools must package that manifest root, not whichever nested directory the
    shell happens to be using.
    """

    current = Path(start).resolve()
    if current.is_file():
        current = current.parent
    for candidate in (current, *current.parents):
        if (candidate / MANIFEST_NAME).is_file():
            return candidate
    return None


def load_deployment_manifest(app_dir: str | Path) -> DeploymentManifest:
    root = Path(app_dir).resolve()
    manifest_path = root / MANIFEST_NAME
    if not manifest_path.is_file():
        raise ManifestValidationError(f"Missing {MANIFEST_NAME}")
    try:
        raw = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, yaml.YAMLError) as exc:
        raise ManifestValidationError(f"Could not read {MANIFEST_NAME}: {exc}") from exc
    if not isinstance(raw, dict):
        raise ManifestValidationError(f"{MANIFEST_NAME} must contain a YAML object")
    try:
        manifest = DeploymentManifest.model_validate(raw)
    except ValidationError as exc:
        raise ManifestValidationError(str(exc)) from exc
    _validate_component_paths(root, manifest)
    return manifest


def validate_artifact_tree(
    app_dir: str | Path,
    *,
    max_files: int = 10_000,
    max_total_bytes: int = 1024 * 1024 * 1024,
) -> ArtifactInventory:
    root = Path(app_dir).resolve()
    if not root.is_dir():
        raise ManifestValidationError("Artifact root is not a directory")

    digest = hashlib.sha256()
    file_count = 0
    total_bytes = 0
    for path in artifact_file_paths(root):
        relative = path.relative_to(root)
        file_count += 1
        if file_count > max_files:
            raise ManifestValidationError(f"Artifact exceeds {max_files} files")
        size = path.stat().st_size
        total_bytes += size
        if total_bytes > max_total_bytes:
            raise ManifestValidationError(
                f"Artifact exceeds {max_total_bytes} total bytes"
            )

        relative_bytes = relative.as_posix().encode("utf-8")
        digest.update(len(relative_bytes).to_bytes(4, "big"))
        digest.update(relative_bytes)
        digest.update(size.to_bytes(8, "big"))
        _validate_file_credentials(path, relative)
        with path.open("rb") as handle:
            while chunk := handle.read(_SECRET_SCAN_CHUNK_BYTES):
                digest.update(chunk)

    if file_count == 0:
        raise ManifestValidationError("Artifact contains no files")
    return ArtifactInventory(
        sha256=digest.hexdigest(),
        file_count=file_count,
        total_bytes=total_bytes,
    )


def artifact_file_paths(app_dir: str | Path) -> list[Path]:
    root = Path(app_dir).resolve()
    if not root.is_dir():
        raise ManifestValidationError("Artifact root is not a directory")
    files: list[Path] = []
    for path in sorted(root.rglob("*"), key=lambda candidate: candidate.as_posix()):
        relative = path.relative_to(root)
        if relative.parts and relative.parts[0] in _IGNORED_ROOT_DIRECTORIES:
            continue
        if len(relative.parts) == 1 and relative.name in _IGNORED_ROOT_FILES:
            continue
        if any(part in _IGNORED_PARTS for part in relative.parts):
            continue
        if relative.name in _IGNORED_RUNTIME_FILES:
            continue
        if path.is_symlink():
            raise ManifestValidationError(f"Symbolic links are not allowed: {relative}")
        if not path.is_file():
            continue
        _validate_artifact_filename(relative)
        files.append(path)
    return files


def validate_cloud_artifact(
    app_dir: str | Path,
) -> tuple[DeploymentManifest, ArtifactInventory]:
    manifest = load_deployment_manifest(app_dir)
    inventory = validate_artifact_tree(app_dir)
    return manifest, inventory


def _relative_path(value: str) -> str:
    path = PurePosixPath(value)
    if (
        not value
        or path.is_absolute()
        or ".." in path.parts
        or value != path.as_posix()
    ):
        raise ValueError("Path must be a normalized relative POSIX path")
    return value


def _validate_component_paths(root: Path, manifest: DeploymentManifest) -> None:
    expected: list[tuple[str, str, bool]] = []
    if manifest.database is not None:
        if isinstance(manifest.database, DatabaseComponent):
            expected.append(("database.migrations", manifest.database.migrations, True))
        else:
            if manifest.database.expand_migrations is not None:
                expected.append(
                    (
                        "database.expand_migrations",
                        manifest.database.expand_migrations,
                        True,
                    )
                )
            if manifest.database.contract_migrations is not None:
                expected.append(
                    (
                        "database.contract_migrations",
                        manifest.database.contract_migrations,
                        True,
                    )
                )
    if manifest.server is not None:
        expected.extend(
            (
                ("server.source", manifest.server.source, True),
                ("server.dockerfile", manifest.server.dockerfile, False),
            )
        )
    if manifest.frontend is not None:
        expected.append(("frontend.source", manifest.frontend.source, True))

    for label, relative, directory in expected:
        relative_path = PurePosixPath(relative)
        root_part = relative_path.parts[0] if relative_path.parts else None
        if root_part in _IGNORED_ROOT_DIRECTORIES or (
            len(relative_path.parts) == 1 and relative_path.name in _IGNORED_ROOT_FILES
        ):
            raise ManifestValidationError(
                f"{label} references AIOS operational metadata excluded from artifacts: "
                f"{relative}"
            )
        candidate = root / relative
        valid = candidate.is_dir() if directory else candidate.is_file()
        if not valid:
            expected_type = "directory" if directory else "file"
            raise ManifestValidationError(
                f"{label} does not reference an existing {expected_type}: {relative}"
            )


def canonical_manifest_bytes(manifest: DeploymentManifest) -> bytes:
    """Return the stable JSON representation used by contract checksums."""

    payload = manifest.model_dump(mode="json", exclude_none=True)
    return json.dumps(
        payload,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")


def canonical_manifest_sha256(manifest: DeploymentManifest) -> str:
    return hashlib.sha256(canonical_manifest_bytes(manifest)).hexdigest()


def canonical_database_change_set_sha256(
    change_set: DatabaseChangeSet,
) -> str:
    payload = change_set.model_dump(mode="json", exclude_none=True)
    canonical = json.dumps(
        payload,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def deployment_manifest_json_schema() -> dict:
    """Return the canonical manifest schema for generated contract docs."""

    return DeploymentManifest.model_json_schema()


def _validate_artifact_filename(relative: Path) -> None:
    name = relative.name
    if name == ".env" or (name.startswith(".env.") and name not in _SAFE_ENV_TEMPLATES):
        raise ManifestValidationError(f"Environment file is not allowed: {relative}")
    if relative.suffix.lower() in _FORBIDDEN_SUFFIXES:
        raise ManifestValidationError(f"Credential file is not allowed: {relative}")


def _validate_file_credentials(path: Path, relative: Path) -> None:
    """Reject credential material without missing values across chunk boundaries."""

    if relative.name in _SAFE_ENV_TEMPLATES:
        with path.open("rb") as handle:
            for line_number, raw_line in enumerate(handle, start=1):
                line = raw_line.strip()
                if not line or line.startswith(b"#"):
                    continue
                match = _ENV_ASSIGNMENT.fullmatch(line)
                if match is None:
                    continue
                value = match.group(1).strip()
                if value not in {b"", b'""', b"''"}:
                    raise ManifestValidationError(
                        f"Non-empty environment template value found in {relative}:"
                        f"{line_number}"
                    )

    overlap = b""
    with path.open("rb") as handle:
        while chunk := handle.read(_SECRET_SCAN_CHUNK_BYTES):
            window = overlap + chunk
            if any(
                pattern.search(window) for pattern in _HIGH_CONFIDENCE_SECRET_PATTERNS
            ):
                raise ManifestValidationError(
                    f"Possible credential material found in {relative}"
                )
            overlap = window[-_SECRET_SCAN_OVERLAP_BYTES:]
