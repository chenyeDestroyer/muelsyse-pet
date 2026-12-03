"""用户附件解析与导出；只处理数据，不执行文档中的程序、宏或指令。"""
import csv
import io
import json
import zipfile
from pathlib import Path

TEXT_SUFFIXES = {'.txt', '.md', '.py', '.json', '.csv', '.tsv', '.js', '.ts', '.html', '.css', '.yaml', '.yml', '.log', '.xml', '.tex', '.sql', '.ipynb'}
OFFICE_SUFFIXES = {'.pdf', '.docx', '.xlsx', '.pptx'}
IMAGE_SUFFIXES = {'.png', '.jpg', '.jpeg', '.webp', '.gif', '.bmp'}
MAX_BYTES = 16 * 1024 * 1024


def safe_name(name):
    """输入文件名；返回不含路径的安全文件名；拒绝路径穿越及 Windows 设备名称。"""
    if not isinstance(name, str) or not name or len(name) > 160 or Path(name).name != name or any(c in name for c in '/\\:') or Path(name).is_reserved() or any(ord(c) < 32 for c in name):
        raise ValueError('文件名无效，请只提供文件名，不含目录')
    return name


def extract_document(name, raw):
    """输入附件原件；将第三方解析器的损坏/缺依赖错误统一为可读的验证错误。"""
    try:
        return _extract_document(name, raw)
    except ValueError:
        raise
    except ImportError:
        raise ValueError('文档依赖未安装，请使用项目 .venv-deepagents 环境') from None
    except Exception as error:
        raise ValueError('文件损坏或格式无法解析（' + type(error).__name__ + '）；请重新导出后上传') from None


def _extract_document(name, raw):
    """输入文件名和二进制原文；返回 text/format/truncated 等提取事实。原件单独保存。"""
    safe_name(name)
    suffix = Path(name).suffix.lower()
    if not raw or len(raw) > MAX_BYTES:
        raise ValueError('文件为空或超过16MB')
    if suffix in {'.docx', '.xlsx', '.pptx'}:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            if sum(x.file_size for x in archive.infolist()) > 64 * 1024 * 1024 or len(archive.infolist()) > 5000:
                raise ValueError('Office文档解压内容过大')
    if suffix in TEXT_SUFFIXES:
        try:
            text = raw.decode('utf-8-sig')
        except UnicodeDecodeError:
            text = raw.decode('gb18030')
        if not text or any(ord(char) < 32 and char not in '\t\r\n' for char in text):
            raise ValueError('文本为空或包含二进制内容')
    elif suffix == '.pdf':
        from pypdf import PdfReader
        reader = PdfReader(io.BytesIO(raw))
        if reader.is_encrypted:
            raise ValueError('请先解密PDF后导入')
        # 此处完整保存原件而未抽取/截断正文；正式解析上限由pdf_parser统一控制。
        # 上传阶段只校验容器，复杂版面/OCR在后台解析，不阻塞网页上传或把丢失公式的文本当正文。
        text = f'[PDF原件已保存，共{len(reader.pages)}物理页；尚未读取正文。请使用document_prepare和document_read_sections获取Markdown、公式及章节来源。]'
    elif suffix == '.docx':
        from docx import Document
        doc = Document(io.BytesIO(raw))
        text = '\n'.join([p.text for p in doc.paragraphs] + [' | '.join(c.text for c in row.cells) for table in doc.tables for row in table.rows])
    elif suffix == '.xlsx':
        from openpyxl import load_workbook
        from openpyxl.utils import get_column_letter
        from openpyxl.worksheet._reader import WorkSheetParser
        book = load_workbook(io.BytesIO(raw), read_only=True, data_only=False)
        try:
            parts = []
            for sheet in book.worksheets:
                parts.append(f'[工作表：{sheet.title}]')
                # iter_rows fills every gap up to the highest coordinate. Parse physical
                # cells only, retaining their addresses even on very sparse worksheets.
                with sheet._get_source() as source:
                    parser = WorkSheetParser(source, sheet._shared_strings, data_only=False,
                        epoch=book.epoch, date_formats=book._date_formats, timedelta_formats=book._timedelta_formats)
                    for row_index, cells in parser.parse():
                        parts.append('\t'.join(f"{get_column_letter(cell['column'])}{row_index}: {cell['value']}"
                                               for cell in cells if cell['value'] is not None))
            text = '\n'.join(parts)
        finally:
            book.close()
    elif suffix == '.pptx':
        from pptx import Presentation
        slides = Presentation(io.BytesIO(raw)).slides
        text = '\n\n'.join(f'[第{i+1}页]\n' + '\n'.join(shape.text for shape in slide.shapes if shape.has_text_frame) for i, slide in enumerate(slides))
    elif suffix in IMAGE_SUFFIXES:
        from PIL import Image
        with Image.open(io.BytesIO(raw)) as image:
            image.verify()
        return {'text': '', 'format': 'image', 'truncated': False, 'notice': '原图已保存；内容须由inspect_image实际读取。'}
    else:
        raise ValueError('支持文本、PDF、DOCX、XLSX、PPTX及常见图片；旧版二进制Office文件请另存为新格式')
    return {'text': text, 'format': suffix.lstrip('.'), 'truncated': False,
            'notice': ('PDF原件已登记，正文尚未解析。请在聊天中请求读取/规划；后台将保留Markdown、公式草稿及原页。'
                       if suffix=='.pdf' else '表格保留公式文本；不会执行宏、代码或外链。版式、扫描图或嵌入对象可能需要视觉补读。')}


def export_document(name, content):
    """输入目标文件名与正文；返回字节串。XLSX正文用CSV，PPTX按空行分页，其余保存正文。"""
    safe_name(name)
    if not isinstance(content, str) or not content.strip():
        raise ValueError('导出正文不能为空')
    suffix = Path(name).suffix.lower()
    out = io.BytesIO()
    if suffix in TEXT_SUFFIXES:
        if suffix == '.json':
            json.loads(content)
        return content.encode('utf-8')
    if suffix == '.docx':
        from docx import Document
        doc = Document()
        for line in content.splitlines():
            doc.add_paragraph(line)
        doc.save(out)
    elif suffix == '.xlsx':
        from openpyxl import Workbook
        book = Workbook()
        for row in csv.reader(io.StringIO(content)):
            # openpyxl otherwise silently shortens a cell beyond the XLSX format limit.
            if any(len(value) > 32767 for value in row):
                raise ValueError('XLSX 单元格最多容纳 32767 个字符，请分成多个单元格或导出为文本。')
            book.active.append(row)
        book.save(out)
    elif suffix == '.pptx':
        from pptx import Presentation
        deck = Presentation()
        sections = [section for section in content.split('\n\n') if section.strip()]
        for section in sections:
            slide = deck.slides.add_slide(deck.slide_layouts[1])
            lines = section.splitlines()
            slide.shapes.title.text = lines[0]
            slide.placeholders[1].text = '\n'.join(lines[1:])
        deck.save(out)
    else:
        raise ValueError('导出支持文本、DOCX、XLSX、PPTX；PDF可通过浏览器打印另存')
    return out.getvalue()
