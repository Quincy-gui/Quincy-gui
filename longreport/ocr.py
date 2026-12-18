"""Run one local Tesseract recognition for the reviewer, entirely over pipes."""
from pathlib import Path
import re
import subprocess

from .sources import _validated_picture


def recognize(image: bytes, ocr: dict) -> str:
    if ocr.get('enabled') is not True:
        raise ValueError('本机 OCR 未启用，请人工核对原图。')
    executable = ocr.get('executable')
    language = ocr.get('language')
    timeout = ocr.get('timeout_seconds')
    if (not isinstance(executable, str) or not Path(executable).is_absolute()
            or executable.startswith(('\\\\', '//'))
            or not isinstance(language, str) or not re.fullmatch(r'[A-Za-z0-9_]+(?:\+[A-Za-z0-9_]+)*', language)
            or type(timeout) is not int or timeout <= 0):
        raise ValueError('请检查本机 OCR 程序路径、语言和超时配置。')

    _validated_picture(image)
    try:
        result = subprocess.run(
            [executable, 'stdin', 'stdout', '-l', language],
            input=image, capture_output=True, timeout=timeout, check=True,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
        )
        text = result.stdout.decode('utf-8').strip()
    except subprocess.TimeoutExpired:
        raise ValueError('本机 OCR 超时，请人工核对原图。') from None
    except (OSError, subprocess.SubprocessError, ValueError):
        raise ValueError('本机 OCR 失败，请检查识别程序和语言包。') from None
    # Tesseract can exit successfully after loading only part of a language set.
    if b'Failed loading language' in result.stderr:
        raise ValueError('OCR 语言包不完整，请手工核对原图。')
    if not text:
        raise ValueError('OCR 未识别到文字，请人工核对原图。')
    return text
