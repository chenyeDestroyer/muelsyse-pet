"""成熟版面解析器适配层：保留物理页、框坐标、公式原图和待核对 OCR 草稿。

parse_pdf 返回 JSON 可序列化字典，只有 page.image_bytes 和 block.image_bytes
为 PNG 字节。调用方须分别写入 assets/page-0001.png 与 assets/<block.id>.png，
然后移除字节字段。bbox 使用原 PDF 的左上原点、point 单位；page 从 1 开始。
PDF 解析在独立子进程中运行，避免 MuPDF 多线程冲突并为每批设置超时。
"""

import hashlib
import importlib.metadata
import json
import math
import re
import sys
import tempfile
import time
import unicodedata
from pathlib import Path

PARSER_VERSION = 'pymupdf-layout-formula-v3-batched'
MAX_BYTES = 16 * 1024 * 1024
MAX_PAGES = 1000
MAX_FORMULAS = 80
MAX_OCR_SECONDS = 100
PARSE_TIMEOUT_SECONDS = 300
PAGE_DPI = 110
FORMULA_DPI = 220


def parser_profile():
    """输入无；返回可缓存的解析器版本、模型状态及资源限制。"""
    from companion_harness.pdf_formula import formula_profile
    versions = {}
    for name in ('pymupdf', 'pymupdf4llm', 'pymupdf-layout'):
        try:
            versions[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            versions[name] = 'missing'
    return {'name': 'PyMuPDF4LLM + PyMuPDF Layout + RapidLaTeXOCR', 'version': PARSER_VERSION,
            'dependencies': versions, 'formula': formula_profile(),
            'limits': {'pages': MAX_PAGES, 'formulas': MAX_FORMULAS, 'ocr_seconds': MAX_OCR_SECONDS,
                       'timeout_seconds': PARSE_TIMEOUT_SECONDS, 'page_dpi': PAGE_DPI, 'formula_dpi': FORMULA_DPI},
            'coordinate_system': 'physical-page, top-left origin, PDF points',
            'verification': 'automatic_extraction_unverified'}


def parse_pdf(raw: bytes, name: str, *, cache_directory=None, progress=None, check=None, use_formula_ocr=True, source_file=None) -> dict:
    """输入原 PDF 字节和文件名；返回页面/块/大纲与 PNG 字节，不修改原件、不执行文档指令。"""
    from .pdf_pipeline import parse_document
    if cache_directory is not None:
        return parse_document(raw,name,cache_directory,progress=progress,check=check,use_formula_ocr=use_formula_ocr,source_file=source_file)
    with tempfile.TemporaryDirectory(prefix='muelsyse-pdf-cache-') as directory:
        return parse_document(raw,name,Path(directory),progress=progress,check=check,use_formula_ocr=use_formula_ocr,source_file=source_file)


def _validate_raw(raw):
    """输入附件字节；检查大小与 PDF 标头，无返回值。"""
    if not isinstance(raw, bytes) or not raw or len(raw) > MAX_BYTES:
        raise ValueError('PDF 为空或超过 16MB')
    if not raw.lstrip().startswith(b'%PDF-'):
        raise ValueError('文件内容不是有效 PDF')


def render_pdf_page(raw, page, bbox=None, dpi=PAGE_DPI):
    """输入 PDF、1 起算页码、可选原页 bbox；返回有像素上限的 PNG，供回看证据。"""
    import pymupdf
    _validate_raw(raw)
    with pymupdf.open(stream=raw, filetype='pdf') as document:
        if document.needs_pass:
            raise ValueError('请先解密 PDF 后导入')
        if not isinstance(page, int) or isinstance(page, bool) or not 1 <= page <= len(document):
            raise ValueError('PDF 页码超出范围')
        return _render(document[page - 1], bbox, dpi)


def _render(page, bbox=None, dpi=PAGE_DPI):
    """输入已打开页面及范围；返回 PNG，限制像素面积避免异常大页面耗尽内存。"""
    import pymupdf
    rectangle = page.rect if bbox is None else pymupdf.Rect(bbox) & page.rect
    if rectangle.is_empty or rectangle.is_infinite or not all(math.isfinite(x) for x in rectangle):
        raise ValueError('页面裁剪范围无效')
    dpi = min(max(float(dpi), 36), 300)
    scale = min(dpi / 72, math.sqrt(12_000_000 / max(rectangle.width * rectangle.height, 1)))
    return page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), clip=rectangle, alpha=False).tobytes('png')


def _panel_ranges(page, boxes):
    """输入页面与版面框；仅在宽页面存在连续空白栏沟时返回独立面板范围。"""
    if page.rect.width < page.rect.height * 1.25:
        return [list(page.rect)]
    spans = sorted((b['bbox'][0], b['bbox'][2]) for b in boxes
                   if b['class'] not in {'page-header', 'page-footer', 'picture'}
                   and b['bbox'][2] - b['bbox'][0] >= 40)
    merged = []
    for left, right in spans:
        if merged and left <= merged[-1][1] + 12:
            merged[-1][1] = max(merged[-1][1], right)
        else:
            merged.append([left, right])
    gaps = [(a[1] + b[0]) / 2 for a, b in zip(merged, merged[1:])
            if b[0] - a[1] >= 24 and a[1] - a[0] >= 100 and b[1] - b[0] >= 100]
    if not gaps or len(gaps) > 2:
        return [list(page.rect)]
    limits = [0] + gaps + [page.rect.width]
    return [[left, 0, right, page.rect.height] for left, right in zip(limits, limits[1:])]


def _looks_like_formula(text):
    """输入短文本；返回是否为漏检公式候选，仅用于提示而不宣称检测正确。"""
    plain = re.sub(r'<[^>]+>|[*`]', '', text).strip()
    if not plain or len(plain) > 220 or re.search(r'[\u4e00-\u9fff]', plain):
        return False
    long_words = re.findall(r'[A-Za-z]{4,}', plain)
    return '=' in plain and len(long_words) <= 3 and (
        plain.count('=') >= 2 or bool(re.search(r'[∑∫∇ΔΩ↦]|\\(?:frac|sum|int)', plain)))


def _expanded_formula_bbox(page, bbox):
    """输入公式框；借助原始字符框补足上标、括号，再加少量留白，返回原页坐标。"""
    import pymupdf
    rectangle = pymupdf.Rect(bbox)
    original = pymupdf.Rect(bbox)
    spans = [char['bbox'] for block in page.get_text('rawdict')['blocks'] if block.get('type') == 0
             for line in block.get('lines', []) for span in line.get('spans', []) for char in span.get('chars', [])
             if char.get('c', '').strip()]
    for _ in range(2):
        grown = pymupdf.Rect(rectangle)
        for box in spans:
            char = pymupdf.Rect(box)
            if (char & rectangle).get_area() > 0 and char.y0 >= original.y0 - 14 and char.y1 <= original.y1 + 14:
                grown |= char
        rectangle = grown
    return list((rectangle + (-2, -2, 2, 2)) & page.rect)


def _clean_heading(text):
    """输入 Markdown 标题；返回适合目录显示的纯文字。"""
    return re.sub(r'<[^>]+>|[#*`]', '', text).strip()


def _reading_order(part):
    """输入成熟解析器的面板结果；存在两个稳定正文列时按栏排序，跨栏图表充当分段边界。"""
    boxes = part['page_boxes']
    candidates = [b for b in boxes if b['class'] == 'text' and b['bbox'][2] - b['bbox'][0] > 110
                  and len(part['text'][slice(*b['pos'])]) > 100]
    clusters = []
    for box in sorted(candidates, key=lambda b: b['bbox'][0]):
        if clusters and abs(box['bbox'][0] - clusters[-1][0]['bbox'][0]) < 16:
            clusters[-1].append(box)
        else:
            clusters.append([box])
    choices = []
    for left_index, left in enumerate(clusters):
        if len(left) < 2:
            continue
        right_edges = sorted(b['bbox'][2] for b in left)
        left_end = right_edges[len(right_edges) // 2]
        for right in clusters[left_index + 1:]:
            right_start = right[0]['bbox'][0]
            if len(right) >= 2 and 8 <= right_start - left_end <= 100:
                choices.append((len(left) + len(right), (left_end + right_start) / 2))
    if not choices:
        return boxes
    gutter = max(choices)[1]
    margins = [b for b in boxes if b['class'] in {'page-header', 'page-footer'}]
    body = [b for b in boxes if b not in margins]
    crossing = sorted([b for b in body if b['bbox'][0] < gutter - 5 and b['bbox'][2] > gutter + 5],
                      key=lambda b: (b['bbox'][1], b['bbox'][0]))
    remaining = [b for b in body if b not in crossing]
    ordered = []
    for boundary in crossing:
        before = [b for b in remaining if (b['bbox'][1] + b['bbox'][3]) / 2 < boundary['bbox'][1]]
        ordered.extend(sorted(before, key=lambda b: (b['bbox'][0] >= gutter, b['bbox'][1], b['bbox'][0])))
        remaining = [b for b in remaining if b not in before]
        ordered.append(boundary)
    ordered.extend(sorted(remaining, key=lambda b: (b['bbox'][0] >= gutter, b['bbox'][1], b['bbox'][0])))
    return margins + ordered


def _parse_pdf_in_process(raw, name, output_directory=None, use_formula_ocr=True, page_start=0, page_end=None):
    """输入 PDF 与可选暂存目录；执行成熟解析器，返回结构和图像，供隔离工作进程使用。"""
    import pymupdf
    import pymupdf4llm
    from companion_harness.pdf_formula import FormulaRecognizer
    _validate_raw(raw)
    started = time.monotonic()
    recognizer = FormulaRecognizer()
    result = {'parser': parser_profile(), 'source_name': name, 'source_sha256': hashlib.sha256(raw).hexdigest(),
              'pages': [], 'outline': [], 'warnings': [], 'status': 'parsed_unverified'}
    formula_count, ocr_elapsed = 0, 0.0
    with pymupdf.open(stream=raw, filetype='pdf') as document:
        if document.needs_pass:
            raise ValueError('请先解密 PDF 后导入')
        if len(document) > MAX_PAGES:
            raise ValueError(f'正式解析最多 {MAX_PAGES} 个物理页，请拆分文档；不会默默截断')
        result['page_count'] = len(document)
        page_end=len(document) if page_end is None else page_end
        if type(page_start) is not int or type(page_end) is not int or not 0<=page_start<page_end<=len(document):
            raise ValueError('解析物理页范围无效')
        for index in range(page_start,page_end):
            page=document[index]
            chunk = pymupdf4llm.to_markdown(document, pages=[index], page_chunks=True,
                                          use_ocr=False, show_progress=False)[0]
            panels = _panel_ranges(page, chunk['page_boxes'])
            chunks = [(chunk, [0, 0, page.rect.width, page.rect.height])]
            warnings = []
            if len(panels) > 1:
                chunks = []
                warnings.append('宽页按连续栏沟拆成面板再解析；面板内阅读顺序仍需对照原页核对。')
                for panel in panels:
                    with pymupdf.open() as temporary:
                        target = temporary.new_page(width=panel[2] - panel[0], height=panel[3] - panel[1])
                        target.show_pdf_page(target.rect, document, index, clip=pymupdf.Rect(panel))
                        part = pymupdf4llm.to_markdown(temporary, page_chunks=True, use_ocr=False, show_progress=False)[0]
                        chunks.append((part, panel))
            page_result = {'page': index + 1, 'width': page.rect.width, 'height': page.rect.height,
                           'markdown': '', 'blocks': [], 'warnings': warnings,
                           'page_label': page.get_label() or str(index + 1)}
            parts = [f'## 物理页 {index + 1}\n\n[查看原页](assets/page-{index + 1:04d}.png)']
            _put_image(page_result, _render(page), f'page-{index + 1:04d}.png', output_directory)
            for panel_index, (part, panel) in enumerate(chunks):
                if len(chunks) > 1:
                    parts.append(f'<!-- 面板 {panel_index + 1}；原页范围 {panel} -->')
                for box in _reading_order(part):
                    text = part['text'][slice(*box['pos'])].strip()
                    label = box['class']
                    bbox = [float(box['bbox'][0] + panel[0]), float(box['bbox'][1] + panel[1]),
                            float(box['bbox'][2] + panel[0]), float(box['bbox'][3] + panel[1])]
                    block_id = f'p{index + 1:04d}-b{len(page_result["blocks"]) + 1:04d}'
                    block = {'id': block_id, 'page': index + 1, 'label': label, 'bbox': bbox,
                             'text': text, 'latex': '', 'status': 'extracted_unverified', 'warnings': [],
                             'panel': panel_index + 1}
                    width, height = bbox[2] - bbox[0], bbox[3] - bbox[1]
                    picture_formula = label == 'picture' and 12 <= height <= 90 and width / max(height, 1) > 2.2
                    text_formula = label == 'text' and _looks_like_formula(text)
                    if label == 'formula' or picture_formula or text_formula:
                        formula_count += 1
                        block['label'] = 'formula'
                        block['detection'] = 'layout' if label == 'formula' else 'candidate'
                        block['bbox'] = _expanded_formula_bbox(page, bbox) if label != 'picture' else bbox
                        block['native_text'] = page.get_text('text', clip=pymupdf.Rect(block['bbox'])).strip()
                        picture = _render(page, block['bbox'], FORMULA_DPI)
                        _put_image(block, picture, block_id + '.png', output_directory)
                        if use_formula_ocr and formula_count <= MAX_FORMULAS and ocr_elapsed < MAX_OCR_SECONDS:
                            before_ocr = time.monotonic()
                            block.update(recognizer.recognize(picture))
                            ocr_elapsed += time.monotonic() - before_ocr
                        else:
                            block.update(status='image_only', warnings=['未运行公式 OCR 或达到预算；原公式图已保留。'])
                        if block['detection'] == 'candidate':
                            block['warnings'].append('公式候选来自短文本或图像形状；也可能是普通插图，请核对。')
                        # 混合块也可能包含中文解释。保留原文字层，不把未核对OCR替换成正文事实。
                        if block['native_text']:
                            parts.append('> 公式区域原文字层（断行、上下标与符号可能失真）：\n\n'+block['native_text'])
                        parts.append('> 公式以原图为准；OCR草稿单独保存在块记录中，尚未核对。')
                        parts.append(f'![公式原图 {block_id}](assets/{block_id}.png)')
                        parts.extend('> ' + warning for warning in block['warnings'])
                    elif label in {'picture', 'table'}:
                        _put_image(block, _render(page, bbox, 150), block_id + '.png', output_directory)
                        parts.append(text)
                        parts.append(f'![{label} 原图 {block_id}](assets/{block_id}.png)')
                        if label == 'picture':
                            block['warnings'].append('图示尚未进行视觉理解；图中文字或公式可能未转写。')
                        else:
                            block['warnings'].append('表格自动结构与数值尚未核对，请对照原图。')
                    elif label not in {'page-header', 'page-footer'}:
                        parts.append(text)
                    if label == 'section-header' and text:
                        title = _clean_heading(text)
                        block['title'] = title
                        result['outline'].append({'id': block_id, 'block_id': block_id, 'page': index + 1,
                                                  'title': title, 'level': min(6, max(1, len(text) - len(text.lstrip('#')))),
                                                  'bbox': bbox, 'status': 'layout_inferred'})
                    if any(unicodedata.category(char) == 'Co' or char == '\ufffd' for char in text):
                        block['warnings'].append('原 PDF 字体含私用或替代字符；此块的数学字形可能失真。')
                    page_result['blocks'].append(block)
            native_page=page.get_text().strip()
            if len(parts)==1 and native_page:
                # 短页的所有文字偶尔都被版面模型标成页眉；不可把有文字的页变成空正文。
                parts.append('> 版面未保留正文，以下回退为原生文字层；阅读顺序与数学符号需核对。\n\n'+native_page)
                warnings.append('版面正文为空，已回退保留原生文字层。')
            if not native_page:
                warnings.append('此页无可提取文本；当前未运行整页文字 OCR，请读取保留的原页图。')
            if any(b['label'] == 'formula' for b in page_result['blocks']):
                warnings.append('本页公式自动识别未经人工核对；上下标、DCT/DGT、q/Q 等可能有误。')
            page_result['markdown'] = '\n\n'.join(p for p in parts if p)
            result['pages'].append(page_result)
    result['formula_count'] = formula_count
    result['formula_ocr_count'] = sum(bool(b['latex']) for p in result['pages'] for b in p['blocks'])
    result['elapsed_seconds'] = round(time.monotonic() - started, 2)
    result['warnings'] = ['结构、阅读顺序、表格和公式均为自动提取结果，未作全文人工校验。',
                          '原页图完整保留；未被识别为公式的行内公式仍可能需要视觉核对。']
    if formula_count and not result['formula_ocr_count']:
        result['warnings'].append('没有可用 LaTeX 草稿；公式须通过原图读取。')
    return result


def _put_image(target, image_bytes, filename, directory):
    """输入结果项与 PNG；内存模式附字节，工作进程模式暂存并附相对文件名。"""
    if directory is None:
        target['image_bytes'] = image_bytes
    else:
        assets = Path(directory) / 'assets'
        assets.mkdir(exist_ok=True)
        (assets / filename).write_bytes(image_bytes)
        target['_image_file'] = 'assets/' + filename


def _worker(source, output, page_start=0, page_end=None, use_formula_ocr=True):
    """输入固定临时路径；执行解析并写 JSON，错误仅返回明确消息而不泄漏环境配置。"""
    try:
        result = _parse_pdf_in_process(Path(source).read_bytes(), 'source.pdf', Path(output).parent,
                                      use_formula_ocr=use_formula_ocr,page_start=page_start,page_end=page_end)
        Path(output).write_text(json.dumps(result, ensure_ascii=False), encoding='utf-8')
    except Exception as error:
        message = str(error) if isinstance(error, ValueError) else 'PDF 解析失败（' + type(error).__name__ + '）'
        Path(output).write_text(json.dumps({'error': message}, ensure_ascii=False), encoding='utf-8')
        raise SystemExit(1)


if __name__ == '__main__':
    if len(sys.argv) == 4 and sys.argv[1] == '--worker':
        _worker(sys.argv[2], sys.argv[3])
    elif len(sys.argv)==7 and sys.argv[1]=='--batch-worker':
        _worker(sys.argv[2],sys.argv[3],int(sys.argv[4]),int(sys.argv[5]),sys.argv[6]=='1')
    else:
        raise SystemExit('此模块由 parse_pdf 调用，不作为独立命令行解析器。')
