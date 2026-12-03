"""本地公式 OCR：输入公式 PNG，返回未经人工核对的 LaTeX 草稿与警告。"""

import hashlib
import importlib.metadata
import importlib.util
import re
from pathlib import Path

MODEL_RELEASE = 'https://github.com/RapidAI/RapidLaTeXOCR/releases/download/v0.0.0/'
MODEL_FILES = ('image_resizer.onnx', 'encoder.onnx', 'decoder.onnx', 'tokenizer.json')


def model_directory():
    """输入无；返回已安装 OCR 包的模型目录，不创建目录、不触发下载。"""
    spec = importlib.util.find_spec('rapid_latex_ocr')
    if spec is None or not spec.origin:
        raise ImportError('请安装 requirements-pdf-parser.txt 中的公式 OCR 依赖')
    return Path(spec.origin).parent / 'models'


def formula_profile():
    """输入无；返回依赖和本地模型指纹，供解析缓存失效判断使用。"""
    try:
        directory = model_directory()
        files = {name: (directory / name).stat().st_size if (directory / name).is_file() else 0
                 for name in MODEL_FILES}
        return {'engine': 'RapidLaTeXOCR', 'version': importlib.metadata.version('rapid-latex-ocr'),
                'model_release': 'v0.0.0', 'model_files': files,
                'available': all(files.values())}
    except (ImportError, OSError, importlib.metadata.PackageNotFoundError):
        return {'engine': 'RapidLaTeXOCR', 'available': False}


class FormulaRecognizer:
    """延迟加载 CPU 模型；同一图片只识别一次，缺模型时保留图片而不联网。"""

    def __init__(self):
        """输入无；创建尚未加载模型的识别器，返回实例。"""
        self.engine = None
        self.unavailable = ''
        self.cache = {}

    def recognize(self, image_bytes):
        """输入 PNG 字节；返回 latex/status/warnings；OCR 成功也始终为未核对状态。"""
        digest = hashlib.sha256(image_bytes).hexdigest()
        if digest in self.cache:
            return dict(self.cache[digest])
        if self.unavailable:
            return {'latex': '', 'status': 'image_only', 'warnings': [self.unavailable]}
        try:
            if self.engine is None:
                directory = model_directory()
                if not all((directory / n).is_file() for n in MODEL_FILES):
                    raise FileNotFoundError('公式模型尚未预先安装')
                from rapid_latex_ocr import LaTeXOCR
                # 显式传入本地路径，禁止第三方库在读取用户文档时偷偷下载模型。
                self.engine = LaTeXOCR(
                    image_resizer_path=directory / MODEL_FILES[0], encoder_path=directory / MODEL_FILES[1],
                    decoder_path=directory / MODEL_FILES[2], tokenizer_json=directory / MODEL_FILES[3])
            latex, elapsed = self.engine(image_bytes)
            latex = str(latex).strip()
            suspicious = (not latex or len(latex) > 1400 or latex.count('\\qquad') > 12
                          or latex.count('{') != latex.count('}')
                          or bool(re.search(r'(\S{2,20})(?:\s*\1){8}', latex)))
            if suspicious:
                result = {'latex': '', 'status': 'ocr_rejected', 'ocr_draft': latex,
                          'warnings': ['公式 OCR 产生重复、截断或不完整表达式；仅以原公式图为证据。']}
            else:
                result = {'latex': latex, 'status': 'ocr_unverified',
                          'warnings': ['本地 OCR 草稿未经核对；字母大小写、上下标、算子与括号可能误识别。']}
                # 真实样本中观察到的具体风险必须留给下游，不能静默修成看似可靠的公式。
                if 'DGT' in latex or 'D G T' in latex:
                    result['warnings'].append('检测到 DGT：此类字形可能把原文 DCT 误读为 DGT，请对照裁剪图。')
            result['ocr_seconds'] = round(float(elapsed), 3)
            self.cache[digest] = result
            return dict(result)
        except Exception as error:
            self.unavailable = '公式 OCR 不可用（' + type(error).__name__ + '）；已保留原公式图。'
            return {'latex': '', 'status': 'image_only', 'warnings': [self.unavailable]}


def install_models():
    """输入无；仅显式安装命令下载官方模型到依赖目录，返回已安装文件名。"""
    import urllib.request
    directory = model_directory()
    directory.mkdir(parents=True, exist_ok=True)
    for name in MODEL_FILES:
        target = directory / name
        if target.is_file() and target.stat().st_size > 10000:
            continue
        temporary = target.with_suffix(target.suffix + '.download')
        try:
            with urllib.request.urlopen(MODEL_RELEASE + name, timeout=60) as response, temporary.open('wb') as out:
                while chunk := response.read(1024 * 1024):
                    out.write(chunk)
            if temporary.stat().st_size < 10000:
                raise ValueError('模型下载内容不完整')
            temporary.replace(target)
        finally:
            temporary.unlink(missing_ok=True)
    return list(MODEL_FILES)


if __name__ == '__main__':
    import sys
    if sys.argv[1:] != ['--install-models']:
        raise SystemExit('用法：python -m companion_harness.pdf_formula --install-models')
    print(install_models())
