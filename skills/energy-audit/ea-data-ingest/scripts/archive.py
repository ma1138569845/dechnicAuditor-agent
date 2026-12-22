from __future__ import annotations

import hashlib
import os
import re
import stat
import zipfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath


class ArchiveError(Exception):
    pass


@dataclass(frozen=True)
class ArchiveLimits:
    max_entries: int = 500
    max_total_bytes: int = 200 * 1024 * 1024
    max_file_bytes: int = 50 * 1024 * 1024
    max_compression_ratio: int = 200


@dataclass(frozen=True)
class ArchiveFile:
    path: Path
    relative_path: str
    source: str
    size: int


@dataclass(frozen=True)
class ArchiveExclusion:
    path: str
    source: str
    reason: str


@dataclass
class ArchiveResult:
    files: list[ArchiveFile]
    excluded: list[ArchiveExclusion]
    errors: list[dict[str, str]]


FORBIDDEN_ARCHIVE_EXTENSIONS = {
    ".exe",
    ".dll",
    ".bat",
    ".cmd",
    ".com",
    ".msi",
    ".scr",
    ".ps1",
    ".vbs",
    ".vbe",
    ".js",
    ".jse",
    ".wsf",
    ".wsh",
    ".hta",
    ".jar",
    ".lnk",
    ".sh",
    ".bash",
    ".py",
    ".pl",
    ".rb",
    ".php",
    ".html",
    ".htm",
    ".svg",
    ".docm",
    ".xlsm",
    ".xlsb",
    ".pptm",
    ".dotm",
    ".xltm",
    ".xlam",
}
NESTED_ARCHIVE_EXTENSIONS = {".zip", ".rar", ".7z", ".tar", ".gz", ".tgz", ".bz2", ".xz", ".cab", ".iso"}
WINDOWS_RESERVED_NAMES = {
    "con",
    "prn",
    "aux",
    "nul",
    *(f"com{index}" for index in range(1, 10)),
    *(f"lpt{index}" for index in range(1, 10)),
}
_DRIVE_PREFIX = re.compile(r"^[A-Za-z]:")


def _safe_stem(value: str) -> str:
    stem = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff._-]+", "_", value).strip("._")
    return (stem or "archive")[:60]


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _safe_member_parts(name: str) -> tuple[str, ...]:
    normalized = str(name or "").replace("\\", "/")
    if not normalized or "\x00" in normalized:
        raise ArchiveError("压缩包中存在非法空路径或控制字符")
    if normalized.startswith("/") or _DRIVE_PREFIX.match(normalized):
        raise ArchiveError(f"压缩包包含绝对路径: {name}")
    raw_parts = [part for part in normalized.split("/") if part not in {"", "."}]
    if not raw_parts or any(part == ".." for part in raw_parts):
        raise ArchiveError(f"压缩包包含路径穿越: {name}")
    for part in raw_parts:
        if len(part) > 180:
            raise ArchiveError(f"压缩包文件名过长: {name}")
        if part.endswith((" ", ".")):
            raise ArchiveError(f"压缩包文件名非法: {name}")
        base = part.split(".", 1)[0].strip().lower()
        if base in WINDOWS_RESERVED_NAMES:
            raise ArchiveError(f"压缩包包含 Windows 保留文件名: {name}")
    return tuple(raw_parts)


def _validate_zip_info(info: zipfile.ZipInfo) -> tuple[str, ...]:
    if info.flag_bits & 0x1:
        raise ArchiveError(f"不支持加密压缩包条目: {info.filename}")
    parts = _safe_member_parts(info.filename)
    mode = (info.external_attr >> 16) & 0xFFFF
    if mode:
        if stat.S_ISLNK(mode):
            raise ArchiveError(f"压缩包不允许包含符号链接: {info.filename}")
        if not (stat.S_ISREG(mode) or stat.S_ISDIR(mode)):
            raise ArchiveError(f"压缩包包含特殊文件类型: {info.filename}")
    return parts


def _is_forbidden_entry(parts: tuple[str, ...]) -> bool:
    return PurePosixPath(*parts).suffix.lower() in FORBIDDEN_ARCHIVE_EXTENSIONS


def _is_nested_archive(parts: tuple[str, ...]) -> bool:
    return PurePosixPath(*parts).suffix.lower() in NESTED_ARCHIVE_EXTENSIONS


def extract_zip(
    archive_path: Path,
    destination_root: Path,
    logical_prefix: str,
    *,
    limits: ArchiveLimits | None = None,
) -> tuple[list[ArchiveFile], list[ArchiveExclusion]]:
    limits = limits or ArchiveLimits()
    archive_path = Path(archive_path)
    destination_root = Path(destination_root)
    try:
        zip_file = zipfile.ZipFile(archive_path, "r")
    except (zipfile.BadZipFile, OSError) as exc:
        raise ArchiveError(f"无法读取压缩包: {archive_path.name}") from exc

    with zip_file:
        infos = zip_file.infolist()
        if len(infos) > limits.max_entries:
            raise ArchiveError(f"压缩包条目数超过上限 {limits.max_entries}")

        seen_files: set[str] = set()
        total_uncompressed = 0
        accepted: list[tuple[zipfile.ZipInfo, tuple[str, ...]]] = []
        excluded: list[ArchiveExclusion] = []

        for info in infos:
            parts = _validate_zip_info(info)
            if info.is_dir():
                continue
            key = "/".join(parts)
            if key in seen_files:
                raise ArchiveError(f"压缩包包含重复路径: {key}")
            seen_files.add(key)

            if _is_forbidden_entry(parts):
                raise ArchiveError(f"压缩包包含禁止导入的文件类型: {key}")
            if _is_nested_archive(parts):
                excluded.append(
                    ArchiveExclusion(
                        path=f"{logical_prefix}/{key}",
                        source=archive_path.name,
                        reason="嵌套压缩包不允许递归展开",
                    )
                )
                continue
            if info.file_size > limits.max_file_bytes:
                excluded.append(
                    ArchiveExclusion(
                        path=f"{logical_prefix}/{key}",
                        source=archive_path.name,
                        reason=f"单个文件超过大小上限 {limits.max_file_bytes} 字节",
                    )
                )
                continue
            if (
                info.file_size >= 4 * 1024 * 1024
                and info.compress_size > 0
                and info.file_size / info.compress_size > limits.max_compression_ratio
            ):
                raise ArchiveError(f"压缩包疑似压缩炸弹: {key}")
            total_uncompressed += info.file_size
            if total_uncompressed > limits.max_total_bytes:
                raise ArchiveError("压缩包解压后总大小超过上限")
            accepted.append((info, parts))

        digest = _sha256_file(archive_path)[:12]
        destination = destination_root / "_unpacked" / f"{_safe_stem(archive_path.stem)}-{digest}"
        destination_resolved = destination.resolve()
        destination.mkdir(parents=True, exist_ok=True)

        files: list[ArchiveFile] = []
        for info, parts in accepted:
            target = destination.joinpath(*parts)
            target_resolved = target.resolve()
            if not target_resolved.is_relative_to(destination_resolved):
                raise ArchiveError(f"压缩包路径穿越: {info.filename}")
            target.parent.mkdir(parents=True, exist_ok=True)
            written = 0
            try:
                with zip_file.open(info, "r") as source, target.open("wb") as sink:
                    while True:
                        chunk = source.read(64 * 1024)
                        if not chunk:
                            break
                        written += len(chunk)
                        if written > limits.max_file_bytes or written > info.file_size:
                            raise ArchiveError(f"压缩包条目大小异常: {info.filename}")
                        sink.write(chunk)
            except ArchiveError:
                raise
            except (OSError, RuntimeError, zipfile.BadZipFile) as exc:
                raise ArchiveError(f"解压失败: {info.filename}") from exc

            member_key = "/".join(parts)
            files.append(
                ArchiveFile(
                    path=target,
                    relative_path=f"{logical_prefix}/{member_key}",
                    source=f"{archive_path.name}!{member_key}",
                    size=written,
                )
            )
    return files, excluded


def _is_relative_to(path: Path, parent: Path) -> bool:
    try:
        path.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


def collect_input_files(
    input_path: Path,
    output_dir: Path,
    *,
    limits: ArchiveLimits | None = None,
) -> ArchiveResult:
    limits = limits or ArchiveLimits()
    input_path = Path(input_path).resolve()
    output_dir = Path(output_dir).resolve()
    if not input_path.exists():
        raise ArchiveError(f"输入路径不存在: {input_path}")

    if input_path.is_file():
        if input_path.suffix.lower() == ".zip":
            files, excluded = extract_zip(
                input_path,
                output_dir,
                input_path.name,
                limits=limits,
            )
            return ArchiveResult(files=files, excluded=excluded, errors=[])
        size = input_path.stat().st_size
        if size > limits.max_file_bytes:
            raise ArchiveError(f"输入文件超过大小上限 {limits.max_file_bytes} 字节")
        return ArchiveResult(
            files=[
                ArchiveFile(
                    path=input_path,
                    relative_path=input_path.name,
                    source=input_path.name,
                    size=size,
                )
            ],
            excluded=[],
            errors=[],
        )

    files: list[ArchiveFile] = []
    excluded: list[ArchiveExclusion] = []
    errors: list[dict[str, str]] = []
    input_resolved = input_path.resolve()

    for current_root, dir_names, file_names in os.walk(input_path, topdown=True, followlinks=False):
        root_path = Path(current_root)
        kept_dirs: list[str] = []
        for dir_name in sorted(dir_names):
            candidate = root_path / dir_name
            if candidate.is_symlink() or not _is_relative_to(candidate, input_resolved):
                excluded.append(
                    ArchiveExclusion(
                        path=candidate.relative_to(input_resolved).as_posix(),
                        source=candidate.name,
                        reason="不跟随符号链接或指向输入目录之外的目录",
                    )
                )
                continue
            candidate_resolved = candidate.resolve()
            if candidate_resolved == output_dir or _is_relative_to(candidate_resolved, output_dir):
                continue
            kept_dirs.append(dir_name)
        dir_names[:] = kept_dirs

        for file_name in sorted(file_names):
            candidate = root_path / file_name
            rel = candidate.relative_to(input_resolved).as_posix()
            if candidate.is_symlink():
                excluded.append(
                    ArchiveExclusion(path=rel, source=file_name, reason="不处理符号链接文件")
                )
                continue
            if not _is_relative_to(candidate, input_resolved):
                excluded.append(
                    ArchiveExclusion(path=rel, source=file_name, reason="文件指向输入目录之外")
                )
                continue
            if candidate.resolve() == output_dir or _is_relative_to(candidate.resolve(), output_dir):
                continue
            if candidate.suffix.lower() == ".zip":
                try:
                    zip_files, zip_excluded = extract_zip(
                        candidate,
                        output_dir,
                        rel,
                        limits=limits,
                    )
                    files.extend(zip_files)
                    excluded.extend(zip_excluded)
                except ArchiveError as exc:
                    errors.append({"path": rel, "reason": str(exc)})
                continue
            size = candidate.stat().st_size
            files.append(
                ArchiveFile(
                    path=candidate,
                    relative_path=rel,
                    source=rel,
                    size=size,
                )
            )

    files.sort(key=lambda item: item.relative_path)
    return ArchiveResult(files=files, excluded=excluded, errors=errors)
