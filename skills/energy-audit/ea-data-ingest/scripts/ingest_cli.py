#!/usr/bin/env python3
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from collections import Counter
from dataclasses import asdict
from datetime import datetime, timezone, UTC
from pathlib import Path
from typing import Any, Sequence


SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from archive import ArchiveError, collect_input_files
from catalog import Catalog
from classify_files import classify_file
from excel_energy import RawEnergyRecord, parse_energy_file
from write_plan import build_write_plan
from writer_client import post_write_plan


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    if args.customer_id <= 0:
        return _print_cli_error("customer_id 必须是正整数")
    if args.project_id is not None and args.project_id <= 0:
        return _print_cli_error("project_id 必须是正整数")
    if not 0 <= args.confidence_threshold <= 1:
        return _print_cli_error("confidence_threshold 必须在 0 到 1 之间")

    input_path = Path(args.input).expanduser().resolve()
    if not input_path.exists():
        return _print_cli_error(f"输入路径不存在: {input_path}")
    output_dir = (
        Path(args.output).expanduser().resolve()
        if args.output
        else _default_output_dir(input_path)
    )
    output_dir.mkdir(parents=True, exist_ok=True)
    generated_at = _utc_now()
    job_id = (
        args.job_id.strip()
        if args.job_id
        else _default_job_id(input_path, args.customer_id, args.project_id)
    )

    report: dict[str, Any] = {
        "schema_version": "1.0",
        "status": "running",
        "job_id": job_id,
        "customer_id": args.customer_id,
        "project_id": args.project_id,
        "mode": "fill_blanks",
        "generated_at": generated_at,
        "input": str(input_path),
        "summary": {},
        "files": [],
        "excluded": [],
        "archive_errors": [],
        "rejected": [],
    }
    plan_path = output_dir / "write_plan.json"
    report_path = output_dir / "report.json"

    try:
        archive_result = collect_input_files(input_path, output_dir)
    except ArchiveError as exc:
        report["status"] = "failed"
        report["archive_errors"] = [{"path": str(input_path), "reason": str(exc)}]
        report["summary"] = _build_report_summary([], archive_result=None, plan_summary={})
        _write_json_atomic(report_path, report)
        return _print_cli_error(str(exc), report_path=report_path)

    catalog = Catalog.load()
    raw_records: list[RawEnergyRecord] = []
    files_report: list[dict[str, Any]] = []
    for archive_file in archive_result.files:
        classification = classify_file(archive_file.path, archive_file.relative_path)
        entry: dict[str, Any] = {
            "path": archive_file.relative_path,
            "file": archive_file.path.name,
            "source": archive_file.source,
            "category": classification.category,
            "supported": classification.supported,
            "likely_energy": classification.likely_energy,
            "status": "skipped",
            "reason": classification.reason,
            "layouts": [],
            "issues": [],
            "raw_records": 0,
            "accepted_records": 0,
            "rejected_records": 0,
        }
        if classification.supported:
            parse_result = parse_energy_file(
                archive_file.path,
                archive_file.relative_path,
                catalog,
                default_is_alone=args.default_is_alone,
            )
            entry.update(
                {
                    "status": parse_result.status,
                    "reason": parse_result.reason,
                    "layouts": parse_result.layouts,
                    "issues": parse_result.issues,
                    "raw_records": len(parse_result.records),
                }
            )
            if parse_result.status == "parsed":
                raw_records.extend(parse_result.records)
        files_report.append(entry)

    plan_result = build_write_plan(
        raw_records,
        customer_id=args.customer_id,
        project_id=args.project_id,
        job_id=job_id,
        catalog=catalog,
        confidence_threshold=args.confidence_threshold,
        generated_at=generated_at,
    )
    accepted_by_path, rejected_by_path = _count_by_source(plan_result)
    for entry in files_report:
        entry["accepted_records"] = accepted_by_path.get(entry["path"], 0)
        entry["rejected_records"] = rejected_by_path.get(entry["path"], 0)

    report["status"] = "completed"
    report["files"] = files_report
    report["excluded"] = [asdict(item) for item in archive_result.excluded]
    report["archive_errors"] = archive_result.errors
    report["rejected"] = plan_result.rejected
    report["write_plan_file"] = str(plan_path)
    report["summary"] = _build_report_summary(
        files_report,
        archive_result=archive_result,
        plan_summary=plan_result.summary,
    )
    _write_json_atomic(plan_path, plan_result.plan)
    _write_json_atomic(report_path, report)

    exit_code = 0
    write_result_summary: dict[str, Any] | None = None
    if args.write_url:
        token = args.token if args.token is not None else os.environ.get("EA_ACCESS_TOKEN")
        payload = {
            "schema_version": plan_result.plan["schema_version"],
            "job_id": job_id,
            "customer_id": args.customer_id,
            "project_id": args.project_id,
            "mode": "fill_blanks",
            "generated_at": generated_at,
            "summary": plan_result.summary,
            "records": plan_result.plan["records"],
        }
        transport = post_write_plan(
            args.write_url,
            payload,
            token=token,
            timeout=args.timeout,
        )
        write_result = {
            "job_id": job_id,
            "write_url": args.write_url,
            "request_record_count": len(plan_result.plan["records"]),
            **transport,
        }
        write_result_path = output_dir / "write_result.json"
        _write_json_atomic(write_result_path, write_result)
        write_result_summary = _summarize_write_result(write_result)
        exit_code = _write_exit_code(write_result)

    print(
        json.dumps(
            {
                "ok": exit_code == 0,
                "job_id": job_id,
                "mode": "fill_blanks",
                "output_dir": str(output_dir),
                "write_plan": str(plan_path),
                "report": str(report_path),
                "summary": report["summary"],
                "write_result": write_result_summary,
            },
            ensure_ascii=False,
        )
    )
    return exit_code


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="识别能源审计资料包并生成/提交当前草稿写入计划"
    )
    parser.add_argument("--input", required=True, help="上传目录、单个文件或 zip 资料包")
    parser.add_argument("--customer-id", required=True, type=int, help="所属客户 ID")
    parser.add_argument("--project-id", type=int, default=None, help="可选项目 ID")
    parser.add_argument("--output", default=None, help="输出目录")
    parser.add_argument(
        "--default-is-alone",
        type=int,
        choices=(0, 1),
        default=1,
        help="未提供单独计量字段时使用的默认值，默认 1",
    )
    parser.add_argument("--job-id", default=None, help="可选任务 ID")
    parser.add_argument("--write-url", default=None, help="Java 草稿写入接口地址")
    parser.add_argument(
        "--token",
        default=None,
        help="Bearer 访问令牌；未提供时读取 EA_ACCESS_TOKEN",
    )
    parser.add_argument(
        "--confidence-threshold",
        type=float,
        default=0.7,
        help="低于该置信度的记录不进入写入计划，默认 0.7",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=30.0,
        help="写入接口超时秒数，默认 30",
    )
    return parser.parse_args(argv)


def _default_output_dir(input_path: Path) -> Path:
    if input_path.is_dir():
        return input_path / "ea-data-ingest-result"
    return input_path.parent / f"{input_path.stem}.ea-data-ingest-result"


def _default_job_id(
    input_path: Path,
    customer_id: int,
    project_id: int | None,
) -> str:
    raw = f"{input_path}|{customer_id}|{project_id if project_id is not None else ''}"
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]
    return f"ingest-{digest}"


def _count_by_source(
    plan_result: Any,
) -> tuple[Counter[str], Counter[str]]:
    accepted: Counter[str] = Counter()
    for record in plan_result.plan["records"]:
        paths = {
            evidence.get("path")
            for evidence in record.get("evidence", [])
            if evidence.get("path")
        }
        for path in paths:
            accepted[path] += 1
    rejected: Counter[str] = Counter()
    for item in plan_result.rejected:
        paths = {
            source.get("path")
            for source in item.get("sources", [])
            if source.get("path")
        }
        for path in paths:
            rejected[path] += 1
    return accepted, rejected


def _build_report_summary(
    files_report: list[dict[str, Any]],
    *,
    archive_result: Any,
    plan_summary: dict[str, Any],
) -> dict[str, Any]:
    return {
        "files_total": len(files_report),
        "files_supported": sum(1 for item in files_report if item["supported"]),
        "files_parsed": sum(1 for item in files_report if item["status"] == "parsed"),
        "files_skipped": sum(1 for item in files_report if item["status"] == "skipped"),
        "files_failed": sum(1 for item in files_report if item["status"] == "failed"),
        "archive_excluded": len(archive_result.excluded) if archive_result else 0,
        "archive_errors": len(archive_result.errors) if archive_result else 0,
        **plan_summary,
    }


def _summarize_write_result(write_result: dict[str, Any]) -> dict[str, Any]:
    response = write_result.get("response")
    data = response
    if isinstance(response, dict) and isinstance(response.get("data"), dict):
        data = response["data"]
    summary: dict[str, Any] = {
        "ok": write_result.get("ok"),
        "http_status": write_result.get("http_status"),
        "error": write_result.get("error"),
    }
    if isinstance(data, dict):
        for key in (
            "total",
            "created",
            "updated",
            "unchanged",
            "skipped",
            "failed",
        ):
            if isinstance(data.get(key), int):
                summary[key] = data[key]
    if isinstance(response, dict) and isinstance(response.get("code"), int):
        summary["business_code"] = response["code"]
        if response.get("msg"):
            summary["message"] = response["msg"]
    return summary


def _write_exit_code(write_result: dict[str, Any]) -> int:
    if not write_result.get("ok"):
        return 1
    response = write_result.get("response")
    if isinstance(response, dict):
        code = response.get("code")
        if isinstance(code, int) and code != 0:
            return 1
        data = response.get("data") if isinstance(response.get("data"), dict) else response
        failed = data.get("failed") if isinstance(data, dict) else None
        if isinstance(failed, int) and failed > 0:
            return 1
    return 0


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_name(f".{path.name}.tmp")
    temp_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    os.replace(temp_path, path)


def _print_cli_error(message: str, *, report_path: Path | None = None) -> int:
    payload: dict[str, Any] = {"ok": False, "error": message}
    if report_path is not None:
        payload["report"] = str(report_path)
    print(json.dumps(payload, ensure_ascii=False))
    return 2


def _utc_now() -> str:
    return (
        datetime.now(UTC)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z")
    )


if __name__ == "__main__":
    raise SystemExit(main())
