"""Batch public searches or reads through Maple's existing InkBox relay."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
import subprocess


def retrieve(operation, value):
    try:
        proc = subprocess.run(
            ['/usr/bin/maple-web', operation, '--', value],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=30, check=True)
        text = proc.stdout.decode('utf-8').strip()
        if not text:
            raise ValueError('Empty result')
    except (OSError, ValueError, subprocess.SubprocessError):
        return {'input': value, 'status': 'unavailable'}
    return {'input': value, 'status': 'retrieved',
            'retrieved_at': datetime.now(timezone.utc).isoformat(), 'content': text}


def batch(operation, values):
    with ThreadPoolExecutor(max_workers=4) as pool:
        yield from pool.map(lambda value: retrieve(operation, value), dict.fromkeys(values))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('operation', choices=['search', 'read', 'fetch'])
    parser.add_argument('values', nargs='+', help='Public queries or URLs. Use fetch for text data such as JSON.')
    args = parser.parse_args()
    for result in batch(args.operation, args.values):
        print(json.dumps(result), flush=True)
