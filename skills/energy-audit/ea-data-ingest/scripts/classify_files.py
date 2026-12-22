from __future__ import annotations

import zipfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from archive import ArchiveLimits, ArchiveError, _safe_member_parts


@dataclass(frozen=True)
class FileClassification:
    category: str
    supported: bool
    reason: str | None
    likely_energy: bool


SUPPORTED_EXTENSIONS = {".xlsx", ".csv"}
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff", ".webp", ".gif"}
WORD_EXTENSIONS = {".doc", ".docx", ".wps", ".rtf"}
MACRO_EXTENSIONS = {".xlsm", ".xlsb", ".docm", ".pptm"}
EXECUTABLE_EXTENSIONS = {
    ".exe",
    ".dll",
    ".bat",
    ".cmd",
    ".com",
    ".msi",
    ".scr",
    ".ps1",
    ".vbs",
    ".js",
    ".jar",
    ".lnk",
    ".sh",
    ".py",
    ".html",
    ".htm",
    ".svg",
}
NESTED_ARCHIVE_EXTENSIONS = {".zip", ".rar", ".7z", ".tar", ".gz", ".tgz", ".bz2", ".xz", ".cab"}
ENERGY_HINTS = (
    "能源",
    "能耗",
    "电费",
    "水费",
    "燃气",
    "气费",
    "热费",
    "供暖",
    "用电",
    "用水",
    "用气",
    "台账",
    "缴费",
    "发票",
    "ledger",
    "energy",
    "utility",
)


def _path_has_energy_hint(path: str) -> bool:
    lowered = path.lower()
    return any(hint in lowered for hint in ENERGY_HINTS)


def validate_xlsx_container(path: Path, limits: ArchiveLimits | None = None) -> str | None:
    limits = limits or ArchiveLimits()
    size = path.stat().st_size
    if size == 0:
        return "Excel 文件为空"
    if size > limits.max_file_bytes:
        return f"Excel 文件超过大小上限 {limits.max_file_bytes} 字节"
    if not zipfile.is_zipfile(path):
        return "文件不是有效的 .xlsx 工作簿"
    try:
        with zipfile.ZipFile(path, "r") as archive:
            infos = archive.infolist()
            if len(infos) > 2000:
                return "工作簿内部条目过多"
            total = 0
            names: set[str] = set()
            for info in infos:
                parts = _safe_member_parts(info.filename)
                key = "/".join(parts)
                if key in names:
                    return f"工作簿包含重复内部路径: {key}"
                names.add(key)
                if info.flag_bits & 0x1:
                    return "工作簿包含加密条目"
                lower = key.lower()
                if lower == "xl/vbaproject.bin":
                    return "工作簿包含宏，不允许自动导入"
                total += info.file_size
                if total > limits.max_total_bytes:
                    return "工作簿解压后总大小超过上限"
                if (
                    info.file_size >= 4 * 1024 * 1024
                    and info.compress_size > 0
                    and info.file_size / info.compress_size > limits.max_compression_ratio
                ):
                    return "工作簿疑似压缩炸弹"
            lower_names = {name.lower() for name in names}
            if "[content_types].xml" not in lower_names or "xl/workbook.xml" not in lower_names:
                return "文件不是标准的 .xlsx 工作簿"
    except (zipfile.BadZipFile, ArchiveError, OSError) as exc:
        return f"Excel 安全检查失败: {exc}"
    return None


def validate_csv_file(path: Path, limits: ArchiveLimits | None = None) -> str | None:
    limits = limits or ArchiveLimits()
    size = path.stat().st_size
    if size == 0:
        return "CSV 文件为空"
    if size > limits.max_file_bytes:
        return f"CSV 文件超过大小上限 {limits.max_file_bytes} 字节"
    try:
        with path.open("rb") as handle:
            sample = handle.read(4096)
    except OSError as exc:
        return f"CSV 文件不可读取: {exc}"
    if not sample.strip(b"\x00 \t\r\n"):
        return "CSV 文件没有有效内容"
    if sample.startswith((b"PK\x03\x04", b"\xd0\xcf\x11\xe0")):
        return "文件实际不是 CSV"
    if b"\x00" in sample and not sample.startswith((b"\xff\xfe", b"\xfe\xff")):
        return "CSV 文件包含二进制内容"
    return None


def classify_file(path: Path, relative_path: str | None = None) -> FileClassification:
    relative = relative_path or path.name
    ext = PurePosixPath(relative.replace("\\", "/")).suffix.lower() or path.suffix.lower()
    hint = _path_has_energy_hint(relative)

    if ext == ".xlsx":
        error = validate_xlsx_container(path)
        if error:
            return FileClassification("invalid_xlsx", False, error, hint)
        return FileClassification("xlsx", True, None, hint)
    if ext == ".csv":
        error = validate_csv_file(path)
        if error:
            return FileClassification("invalid_csv", False, error, hint)
        return FileClassification("csv", True, None, hint)
    if ext == ".xls":
        return FileClassification("legacy_xls", False, "旧版 .xls 暂不支持，请另存为 .xlsx", hint)
    if ext in MACRO_EXTENSIONS:
        return FileClassification("macro_excel", False, "含宏工作簿不允许自动导入", hint)
    if ext == ".pdf":
        return FileClassification("pdf", False, "PDF 暂未接入，待 OCR/VLM 阶段支持", hint)
    if ext in IMAGE_EXTENSIONS:
        return FileClassification("image", False, "图片暂未接入，待 OCR/VLM 阶段支持", hint)
    if ext in WORD_EXTENSIONS:
        return FileClassification("word", False, "Word 文档暂未接入", hint)
    if ext == ".ofd":
        return FileClassification("ofd", False, "OFD 文档暂未接入", hint)
    if ext in NESTED_ARCHIVE_EXTENSIONS:
        return FileClassification("nested_archive", False, "嵌套压缩包不允许递归展开", hint)
    if ext in EXECUTABLE_EXTENSIONS:
        return FileClassification("forbidden", False, "可执行文件或脚本不允许导入", hint)
    return FileClassification("unknown", False, "非能源台账文件或暂不支持的文件类型", hint)
