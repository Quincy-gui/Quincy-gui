"""Validate the project-local configuration once before the service starts."""
from ipaddress import ip_address, ip_network
import json
from pathlib import Path
import re
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
SERVICES = ('llm', 'embedding', 'reranker', 'ocr')
LAN = tuple(ip_network(cidr) for cidr in ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16', 'fc00::/7'))


def internal(address):
    ip = ip_address(address)
    return ip.is_loopback or any(ip in subnet for subnet in LAN)


def validate_url(url):
    try:
        parts = urlsplit(url)
        host = parts.hostname
        if (parts.scheme not in ('http', 'https') or not host or parts.port == 0 or
                parts.username is not None or '?' in url or '#' in url or '\\' in url or
                not url.isascii() or re.search(r'[\s\x00-\x1f\x7f]', url) or
                parts.path.endswith('/chat/completions')):
            raise ValueError
        try:
            ip = ip_address(host)
        except ValueError:
            if not re.fullmatch(r'[a-z0-9][a-z0-9.-]*', host):
                raise ValueError
        else:
            if not internal(ip):
                raise ValueError
    except ValueError:
        raise ValueError('llm.base_url 应为本机或内网的 HTTP(S) 服务根地址，不能包含密钥、查询参数或 /chat/completions。') from None


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError('配置文件存在重复字段。')
    return result


def _read(path):
    try:
        return json.loads(path.read_text(encoding='utf-8-sig'), object_pairs_hook=_unique)
    except json.JSONDecodeError as err:
        raise ValueError(f'JSON 格式错误，检查第 {err.lineno} 行第 {err.colno} 列。') from None
    except (OSError, UnicodeError):
        raise ValueError('无法读取配置文件，请检查文件权限及 UTF-8 编码。') from None


def _apply(defaults, overrides, prefix=''):
    if not isinstance(overrides, dict) or overrides.keys() - defaults.keys():
        raise ValueError(f'{prefix.rstrip(".") or "配置文件"} 含未知字段或结构错误，请对照 config.example.json。')
    for key, value in overrides.items():
        default = defaults[key]
        if type(value) is not type(default):
            raise ValueError(f'{prefix}{key} 类型错误，请对照 config.example.json。')
        if isinstance(default, dict):
            _apply(default, value, prefix + key + '.')
        else:
            defaults[key] = value.strip() if isinstance(value, str) else value


def load(path=ROOT / 'config.local.json'):
    data = _read(ROOT / 'config.example.json')
    if path.exists():
        _apply(data, _read(path))
    if not 1 <= data['server']['port'] <= 65535:
        raise ValueError('server.port 必须是 1 到 65535 之间的整数。')
    filename = data['database']['path']
    if not filename or Path(filename).suffix.lower() not in ('.sqlite3', '.db', '.sqlite'):
        raise ValueError('database.path 必须指定 .sqlite3、.sqlite 或 .db 文件。')
    data['database']['path'] = (path.parent / filename).resolve()
    for name in ('llm', 'ocr'):
        if not 1 <= data[name]['timeout_seconds'] <= 90:
            raise ValueError(f'{name}.timeout_seconds 必须为 1 至 90 秒。')
    llm = data['llm']
    if llm['enabled']:
        llm['base_url'] = llm['base_url'].rstrip('/')
        validate_url(llm['base_url'])
        if not llm['model']:
            raise ValueError('启用模型后需填写 llm.model。')
        if not re.fullmatch('[!-~]*', llm['api_key']):
            raise ValueError('llm.api_key 请仅填写密钥本身，不含空格或换行。')
    for name in ('embedding', 'reranker'):
        entry = data[name]
        if not entry['enabled']:
            continue
        if entry['device'] not in ('cpu', 'cuda'):
            raise ValueError(f'{name}.device 仅支持 cpu 或 cuda。')
        folder = (path.parent / entry['model_path']).resolve()
        if not entry['model_path'] or not folder.is_dir():
            raise ValueError(f'{name}.model_path 请填写已下载的本地模型目录。')
        entry['model_path'] = str(folder)
    ocr = data['ocr']
    if ocr['enabled']:
        exe = (path.parent / ocr['executable']).resolve()
        if not exe.is_file():
            raise ValueError('ocr.executable 请填写本机 Tesseract 程序路径。')
        ocr['executable'] = str(exe)
        if not re.fullmatch(r'[A-Za-z0-9_]+(?:\+[A-Za-z0-9_]+)*', ocr['language']):
            raise ValueError('ocr.language 请使用 chi_sim+eng 这类语言组合。')
    return data


def features(data):
    return {name: data[name]['enabled'] for name in SERVICES}
