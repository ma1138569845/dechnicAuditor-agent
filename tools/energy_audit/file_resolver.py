"""附件文件解析器：文件 ID 串 → 可访问的本地路径。

ts_institution_energy_saving.management_files / award_certificate 存放的是
逗号分隔的附件组 ID（ts_attachment.group_id），例如
`2084205758180147200,2084205783094312960`。本模块负责：

1. 解析 ID 串 → 去重整数列表；
2. 通过 PG 查 ts_attachment 拿到相对路径 attach_url；
3. 用 file.base_url（config.yaml / EA_FILE_BASE_URL）拼出完整 URL；
4. 图片附件（award_certificate / management_files 中的图片）下载到本地缓存，
   供报告内嵌（author 第3章写作用 os.path.exists 校验本地路径）；
5. 文档附件（management_files 中的 PDF/Word）下载 + 提取文字 + LLM 提炼，
   回填第三章 3.1「机构职责」/ 3.2「目标方针」正文（见 enrich_management_info）。

base_url 未配置时整体跳过，不阻塞报告生成。
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING, Dict, List

import requests

from tools.energy_audit._paths import PROJECT_ROOT
from tools.energy_audit.db_config import get_file_base_url

if TYPE_CHECKING:
    from tools.energy_audit.pg_query import PgDataQuery

# 仅处理可内嵌的图片类型；其他格式（docx/pdf 等）不下载
_IMAGE_EXT = ('.png', '.jpg', '.jpeg', '.gif', '.webp', '.bmp')

# 制度文件（文档类型）—— 用于文字提取，非图片展示
_DOC_EXT = ('.pdf', '.docx', '.doc', '.txt', '.md', '.xlsx', '.xls')

_FILE_ID_RE = re.compile(r'\d+')
_MANAGEMENT_TEXT_EXCERPT_LIMIT = 12000
_OCR_MAX_PAGES = 20


def _cache_dir() -> Path:
    """本地下载缓存根目录：{PROJECT_ROOT}/reports/attachments"""
    d = PROJECT_ROOT / 'reports' / 'attachments'
    d.mkdir(parents=True, exist_ok=True)
    return d


def _cache_file_name(name: str, group_id) -> str:
    """附件缓存名：保留原文件名语义，同时用 group_id 消除同名覆盖。

    平台存在多个不同附件都叫 `image.png` 的情况。旧实现直接以原文件名落盘，
    第二个附件会命中第一个文件的“已存在”分支，导致两个设备拿到同一张图，
    甚至一个附件被永久丢失。
    """
    original = Path(str(name or group_id)).name
    stem = Path(original).stem or str(group_id)
    suffix = Path(original).suffix
    stem = re.sub(r'[\\/:*?"<>|\r\n\t]+', '_', stem).strip(' ._') or str(group_id)
    return f"{stem}_{group_id}{suffix}"


def _diagnostic_url(url: str) -> str:
    """诊断只保留 URL 路径，去掉可能含签名 token 的 query/fragment。"""
    return str(url or '').split('?', 1)[0].split('#', 1)[0]


def _diagnostic_error(exc: Exception, url: str) -> str:
    message = str(exc)
    safe_url = _diagnostic_url(url)
    return message.replace(str(url), safe_url) if url else message


def parse_file_ids(file_ids_str: str) -> list[int]:
    """解析逗号分隔的文件 ID 串 → 去重后的整数列表。

    空串 / 非法输入返回 []，不抛异常。
    """
    if not file_ids_str:
        return []
    return sorted({int(m) for m in _FILE_ID_RE.findall(str(file_ids_str))})


def resolve_attachment_urls(file_ids: list[int], base_url: str | None = None,
                            pg: PgDataQuery = None) -> list[dict]:
    """按 group_id 查 ts_attachment，把相对路径拼成完整 URL。

    Returns:
        附件元数据列表，每项 {group_id, name, url}；
        base_url 为空或查不到附件时返回 []。
    """
    base_url = (base_url or get_file_base_url()).rstrip('/')
    if not base_url or not file_ids:
        return []

    from tools.energy_audit.pg_query import PgDataQuery

    close = False
    if pg is None:
        pg = PgDataQuery()
        pg.connect()
        close = True
    try:
        rows = pg.get_attachments(file_ids)
    finally:
        if close:
            pg.disconnect()

    by_id = {r['group_id']: r for r in rows}
    result = []
    for fid in file_ids:
        row = by_id.get(fid)
        if not row:
            continue
        url_path = row.get('attach_url') or ''
        if not url_path.startswith(('http://', 'https://')):
            # 两端各去一斜杠、中间补一斜杠，兼容 attach_url 是否带前导斜杠两种格式
            url_path = f"{base_url.rstrip('/')}/{url_path.lstrip('/')}"
        result.append({
            'group_id': fid,
            'name': row.get('attach_initial_name') or row.get('attach_name') or str(fid),
            'url': url_path,
        })
    return result


def download_attachment_images(attachments: list[dict]) -> list[str]:
    """下载附件图片到本地缓存目录，返回成功下载的本地路径列表。

    仅处理图片类型；非图片 / 下载失败项自动跳过，不影响其他附件。
    """
    if not attachments:
        return []
    dest = _cache_dir()
    paths = []
    for att in attachments:
        url = att.get('url', '')
        name = att.get('name') or str(att.get('group_id', 'file'))
        if not url or not name.lower().endswith(_IMAGE_EXT):
            continue
        target = dest / _cache_file_name(name, att.get('group_id'))
        if target.exists() and target.stat().st_size > 0:
            paths.append(str(target))
            continue
        try:
            resp = requests.get(url, timeout=15)
            resp.raise_for_status()
            target.write_bytes(resp.content)
            paths.append(str(target))
        except Exception as e:
            print(f"[file_resolver] 附件下载失败 {url}: {e}")
    return paths


def enrich_energy_saving_images(proj, base_url: str | None = None, pg: PgDataQuery = None) -> None:
    """为 proj.energy_saving 每条记录解析管理文件 / 获奖证书附件图片。

    原地更新 EnergySaving.management_file_images / award_certificate_images
    为下载后的本地路径。base_url 未配置时直接返回（不抛异常）。
    """
    if not proj.energy_saving:
        return
    base_url = (base_url or get_file_base_url()).rstrip('/')
    if not base_url:
        return

    # 收集全部去重文件 ID（跨条目、跨字段）
    ids = set()
    for es in proj.energy_saving:
        ids |= set(parse_file_ids(es.management_files))
        ids |= set(parse_file_ids(es.award_certificate))
    if not ids:
        return

    atts = resolve_attachment_urls(sorted(ids), base_url=base_url, pg=pg)
    if not atts:
        return

    # 一次下载，按 group_id 建立映射，再回填到各记录
    id2path = {}
    for att in atts:
        paths = download_attachment_images([att])
        if paths:
            id2path[att['group_id']] = paths[0]

    for es in proj.energy_saving:
        es.management_file_images = [
            id2path[i] for i in parse_file_ids(es.management_files) if i in id2path
        ]
        es.award_certificate_images = [
            id2path[i] for i in parse_file_ids(es.award_certificate) if i in id2path
        ]


def download_attachment_docs(
    attachments: list[dict],
    diagnostics: list[dict] | None = None,
) -> list[dict]:
    """下载非图片文档到本地缓存。

    Returns:
        成功可用的 ``[{group_id, path, name}]``。

    ``diagnostics`` 传入列表时，会为每个目标附件追加下载状态、缓存路径和错误。
    这样“目标附件 ID 存在但未下载成功”不再只留在瞬态 stdout，而能随项目落盘，
    供写作契约和报告审查使用。
    """
    if not attachments:
        return []
    dest = _cache_dir()
    docs = []
    for att in attachments:
        url = att.get('url', '')
        name = att.get('name') or str(att.get('group_id', 'file'))
        record = {
            'group_id': att.get('group_id'),
            'name': name,
            'url': _diagnostic_url(url),
            'cache_path': '',
            'download_status': 'pending',
            'extraction_status': 'not_started',
            'text_chars': 0,
            'ocr_used': False,
            'error': '',
        }
        if diagnostics is not None:
            diagnostics.append(record)
        if not url or not name.lower().endswith(_DOC_EXT):
            record['download_status'] = 'unsupported_type' if url else 'missing_url'
            record['error'] = '附件不是可提取文字的文档类型'
            continue
        target = dest / _cache_file_name(name, att.get('group_id'))
        record['cache_path'] = str(target)
        if not (target.exists() and target.stat().st_size > 0):
            try:
                resp = requests.get(url, timeout=20)
                resp.raise_for_status()
                if not resp.content:
                    raise ValueError('下载内容为空')
                target.write_bytes(resp.content)
            except Exception as e:
                error_text = _diagnostic_error(e, url)
                record['download_status'] = 'download_failed'
                record['error'] = error_text
                print(
                    f"[file_resolver] 文档下载失败 {name} "
                    f"(group_id={att.get('group_id')}): {error_text}"
                )
                continue
            record['download_status'] = 'downloaded'
        else:
            record['download_status'] = 'cached'
        docs.append({'group_id': att['group_id'], 'path': str(target), 'name': name})
    return docs


def _extract_pdf_text_layer(path: str) -> str:
    """提取 PDF 文字层；扫描件返回空串。"""
    import pymupdf

    doc = pymupdf.open(str(path))
    try:
        return '\n'.join(page.get_text() for page in doc)
    finally:
        doc.close()


def _ocr_pdf_document(path: str):
    """对无文字层 PDF 做逐页 OCR，返回 ``(text, engine, error)``。

    优先使用 ``rapidocr_onnxruntime``（部署参考依赖），不可用时降级
    ``pytesseract``。两者都未安装/不可运行则返回明确错误，由调用方落盘。
    """
    errors = []

    try:
        import numpy as np
        import pymupdf
        from PIL import Image
        from rapidocr_onnxruntime import RapidOCR

        engine = RapidOCR()
        collected = []
        doc = pymupdf.open(str(path))
        try:
            for page_no, page in enumerate(doc):
                if page_no >= _OCR_MAX_PAGES:
                    break
                pix = page.get_pixmap(matrix=pymupdf.Matrix(2, 2), alpha=False)
                image = Image.frombytes(
                    'RGB',
                    (pix.width, pix.height),
                    pix.samples,
                )
                result, _ = engine(np.asarray(image))
                if result:
                    page_lines = [
                        str(item[1]).strip()
                        for item in result
                        if len(item) > 1 and str(item[1]).strip()
                    ]
                    if page_lines:
                        collected.append('\n'.join(page_lines))
        finally:
            doc.close()
        text = '\n\n'.join(collected).strip()
        if text:
            return text, 'rapidocr', ''
        errors.append('RapidOCR 未识别到文字')
    except Exception as exc:
        errors.append(f'RapidOCR 不可用: {exc}')

    try:
        import pymupdf
        import pytesseract
        from PIL import Image

        collected = []
        doc = pymupdf.open(str(path))
        try:
            for page_no, page in enumerate(doc):
                if page_no >= _OCR_MAX_PAGES:
                    break
                pix = page.get_pixmap(matrix=pymupdf.Matrix(2, 2), alpha=False)
                image = Image.frombytes(
                    'RGB',
                    (pix.width, pix.height),
                    pix.samples,
                )
                try:
                    text = pytesseract.image_to_string(image, lang='chi_sim+eng')
                except Exception:
                    text = pytesseract.image_to_string(image)
                if text.strip():
                    collected.append(text.strip())
        finally:
            doc.close()
        text = '\n\n'.join(collected).strip()
        if text:
            return text, 'pytesseract', ''
        errors.append('pytesseract 未识别到文字')
    except Exception as exc:
        errors.append(f'pytesseract 不可用: {exc}')

    return '', '', '；'.join(errors) or '未安装可用的 OCR 引擎'


def extract_doc_text_with_meta(path: str) -> dict:
    """提取文档文字并返回可持久化的处理元数据。

    PDF 先取文字层；文字层为空时自动 OCR。返回字段：
    ``text`` / ``status`` / ``ocr_used`` / ``engine`` / ``error``。
    """
    result = {
        'text': '',
        'status': '',
        'ocr_used': False,
        'engine': '',
        'error': '',
    }
    low = str(path).lower()
    if not Path(path).is_file():
        result['status'] = 'extract_failed'
        result['error'] = '附件本地缓存不存在'
        return result
    try:
        if low.endswith('.pdf'):
            text = _extract_pdf_text_layer(path)
            if text.strip():
                result.update(text=text, status='text_layer')
                return result
            text, engine, error = _ocr_pdf_document(path)
            if text.strip():
                result.update(
                    text=text,
                    status='ocr',
                    ocr_used=True,
                    engine=engine,
                )
            else:
                result.update(status='extract_failed', error=error)
            return result
        if low.endswith(('.docx', '.doc')):
            import docx
            d = docx.Document(str(path))
            text = '\n'.join(p.text for p in d.paragraphs if p.text.strip())
            result.update(text=text, status='text_layer')
            return result
        if low.endswith(('.txt', '.md')):
            with open(str(path), encoding='utf-8', errors='replace') as f:
                text = f.read()
            result.update(text=text, status='text_layer')
            return result
        if low.endswith(('.xlsx', '.xls')):
            import openpyxl
            wb = openpyxl.load_workbook(str(path), read_only=True, data_only=True)
            lines = []
            for ws in wb.worksheets:
                lines.append(f'【sheet: {ws.title}】')
                for row in ws.iter_rows(values_only=True):
                    cells = [str(c).strip() for c in row if c is not None and str(c).strip()]
                    if cells:
                        lines.append(' | '.join(cells))
            wb.close()
            result.update(text='\n'.join(lines), status='text_layer')
            return result
        result.update(status='unsupported_type', error='不支持的文档类型')
    except Exception as e:
        print(f"[file_resolver] 文档文字提取失败 {path}: {e}")
        result.update(status='extract_failed', error=str(e))
    return result


def extract_doc_text(path: str) -> str:
    """兼容接口：只返回文档文字。"""
    return str(extract_doc_text_with_meta(path).get('text') or '')


def enrich_meter_ledger(proj, base_url: str | None = None, pg: PgDataQuery = None) -> None:
    """计量器具台账附件（ts_institution_energy_meter.ledger_files）：

    下载台账文档 → 提取文字 → 回填 proj.metering.ledger_text，供 author 4.2
    表4.1 台账清单取数。任何一步失败静默跳过，不阻塞采集。
    """
    try:
        ledger_ids = parse_file_ids(getattr(proj.metering, 'ledger_files', ''))
        if not ledger_ids:
            return
        base_url = (base_url or get_file_base_url()).rstrip('/')
        if not base_url:
            return
        atts = resolve_attachment_urls(ledger_ids, base_url=base_url, pg=pg) or []
        docs = download_attachment_docs(atts) or []
        if not docs:
            return
        texts = []
        for d in docs:
            try:
                t = extract_doc_text(d.get('path', ''))
                if t:
                    texts.append(t)
            except Exception:
                continue
        if texts:
            proj.metering.ledger_text = '\n\n'.join(texts)
    except Exception:
        pass


def enrich_management_info(proj, base_url: str | None = None, pg: PgDataQuery = None) -> None:
    """有能源管理制度（energy_management==1）且有制度文件时：
    下载制度文档 → 提取文字 → LLM 提炼，回填 proj.management。

    - management_org      ← 3.1 机构职责
    - management_policy   ← 3.2 目标与方针（合并为一段）

    任何一步失败都不向正文写入“制度不存在”的推断：把附件状态和错误落盘，
    并将已提取的制度原文节选留给写作阶段。只有全文提炼成功时才回填
    management_org / management_policy；缺 LLM 时仍可由作者读取原文节选。
    """
    if not proj.energy_saving:
        return

    # 取最新一条「有制度」且带制度文件的记录
    target = None
    for es in sorted((e for e in proj.energy_saving if e),
                     key=lambda e: e.statistical_year or 0, reverse=True):
        if es.energy_management == 1:
            target = es
            break
    if not target:
        return

    proj.management.source_energy_saving_year = target.statistical_year or 0
    proj.management.source_management_flag = target.energy_management
    proj.management.source_management_files = target.management_files or ''

    ids = parse_file_ids(target.management_files)
    if not ids:
        proj.management.attachment_processing_status = 'no_attachment'
        return

    base_url = (base_url or get_file_base_url()).rstrip('/')
    if not base_url:
        proj.management.attachment_processing_status = 'source_unavailable'
        print(
            "[file_resolver] 管理制度附件已登记，但未配置文件访问地址，"
            "无法下载提取"
        )
        return

    atts = resolve_attachment_urls(ids, base_url=base_url, pg=pg)
    diagnostics = proj.management.attachment_diagnostics
    diagnostics.clear()
    found_ids = {int(att['group_id']) for att in atts}
    for fid in ids:
        if fid not in found_ids:
            diagnostics.append({
                'group_id': fid,
                'name': '',
                'url': '',
                'cache_path': '',
                'download_status': 'not_found',
                'extraction_status': 'not_started',
                'text_chars': 0,
                'ocr_used': False,
                'error': '附件组 ID 在 ts_attachment 中未解析到文件',
            })

    proj.management.source_attachment_names = [
        str(att.get('name') or att.get('group_id')) for att in atts
    ]
    docs = download_attachment_docs(atts, diagnostics=diagnostics)
    if not docs:
        statuses = {row.get('download_status') for row in diagnostics}
        proj.management.attachment_processing_status = (
            'download_failed'
            if 'download_failed' in statuses
            else 'resolve_failed'
            if 'not_found' in statuses and len(statuses) == 1
            else 'unsupported_type'
        )
        print(
            "[file_resolver] 管理制度附件未进入文字提取："
            f"{proj.management.attachment_processing_status}"
        )
        return

    diag_by_id = {row.get('group_id'): row for row in diagnostics}
    texts = []
    ocr_used = False
    for doc in docs:
        meta = extract_doc_text_with_meta(doc['path'])
        diag = diag_by_id.get(doc['group_id'])
        if diag is not None:
            diag['extraction_status'] = meta.get('status') or 'extract_failed'
            diag['text_chars'] = len(str(meta.get('text') or ''))
            diag['ocr_used'] = bool(meta.get('ocr_used'))
            diag['error'] = str(meta.get('error') or '')
        ocr_used = ocr_used or bool(meta.get('ocr_used'))
        if str(meta.get('text') or '').strip():
            texts.append(str(meta['text']))
    if not texts:
        proj.management.attachment_processing_status = 'extract_failed'
        print("[file_resolver] 管理制度附件已下载，但未提取到可读文字")
        return

    full_text = '\n\n'.join(texts)
    proj.management.management_document_chars = len(full_text)
    proj.management.management_document_excerpt = (
        full_text[:_MANAGEMENT_TEXT_EXCERPT_LIMIT].strip()
    )
    proj.management.management_document_ocr_used = ocr_used
    partial = any(
        row.get('download_status') not in {'downloaded', 'cached'}
        or row.get('extraction_status') not in {'text_layer', 'ocr'}
        for row in diagnostics
    )
    proj.management.attachment_processing_status = (
        'text_extracted_partial' if partial else 'text_extracted'
    )

    try:
        from tools.energy_audit.llm_client import summarize_management_docs

        unit = (getattr(getattr(proj, 'base', None), 'unit_short', '')
                or getattr(getattr(proj, 'base', None), 'unit_name', ''))
        res = summarize_management_docs(texts, unit)
    except Exception as exc:
        print(f"[file_resolver] 管理制度全文提炼不可用，保留原文节选: {exc}")
        return

    if res:
        if res.get('org'):
            proj.management.management_org = res['org']
        if res.get('goals_policy'):
            proj.management.management_policy = res['goals_policy']
        if res.get('org') or res.get('goals_policy'):
            proj.management.attachment_processing_status = 'processed'
