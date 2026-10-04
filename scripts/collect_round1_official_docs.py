"""保存本轮官方合同原始字节；不访问推理接口或读取凭据。"""
import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import urllib.request


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    sources = []
    for index, suffix in enumerate(('quick_start/pricing/', 'api/create-chat-completion/',
                                    'quick_start/token_usage/', 'guides/kv_cache/')):
        url = 'https://api-docs.deepseek.com/' + suffix
        with urllib.request.urlopen(url, timeout=30) as response:
            raw = response.read(4 * 1024 * 1024 + 1)
            if len(raw) > 4 * 1024 * 1024:
                raise ValueError('官方页面超出归档上限')
        (args.output / f'{index}.html').write_bytes(raw)
        sources.append({'url': url, 'file': f'{index}.html', 'sha256': hashlib.sha256(raw).hexdigest(), 'bytes': len(raw)})
    value = {'retrieved_utc': datetime.now(timezone.utc).isoformat(), 'sources': sources}
    (args.output / 'index.json').write_bytes((json.dumps(value, ensure_ascii=False, indent=2) + '\n').encode())
    print(json.dumps(value, ensure_ascii=False))


if __name__ == '__main__':
    main()
