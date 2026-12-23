"""Apply an opt-in byte limit to a local-source rclone mirror."""
import argparse
import csv
import json
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory


def literal_pattern(path):
    # Rclone embeds RE2 in {{...}}. Escape glob/regex syntax and line breaks.
    return ''.join(f'\\x{ord(char):02x}' if char in '\\.^$|?*+()[]{}\r\n' else char for char in path)


def run(limit, source, explicit, inferred, report, command):
    exclusions = ['--exclude-from', explicit, '--exclude-from', inferred]
    with TemporaryDirectory(prefix='karu-rclone-names-') as temp:
        filters = Path(temp) / 'excluded'
        count = 0
        with filters.open('w', encoding='utf-8') as rules, subprocess.Popen(
            ['rclone', 'lsf', '-R', '--links', '--csv', '--format', 'p', *exclusions, '--', source],
            stdout=subprocess.PIPE, text=True, encoding='utf-8',
        ) as listing:
            assert listing.stdout is not None
            skipped = set()
            for row in csv.reader(listing.stdout):
                if len(row) != 1:
                    raise ValueError('unexpected rclone listing row')
                name = row[0]
                parts = name.rstrip('/').split('/')
                for index, part in enumerate(parts):
                    if len(os.fsencode(part)) <= limit:
                        continue
                    prefix = '/'.join(parts[:index + 1])
                    is_directory = index < len(parts) - 1 or name.endswith('/')
                    skipped.add((prefix, is_directory))
                    break
            if listing.wait():
                return 2
            for path, is_directory in sorted(skipped):
                suffix = '/**' if is_directory else ''
                rules.write('/{{' + literal_pattern(path) + '}}' + suffix + '\n')
                count += 1
        if report:
            with open(report, 'w', encoding='utf-8', opener=lambda p, flags: os.open(p, flags | os.O_NOFOLLOW, 0o600)) as log:
                for path, is_directory in sorted(skipped):
                    log.write(json.dumps(path + ('/' if is_directory else ''), ensure_ascii=False) + '\n')
        if count:
            print(f'Rclone: skipping {count} over-limit paths' + (f'; see {Path(report).name}' if report else ''),
                  file=sys.stdout if report else sys.stderr, flush=True)
        safety = ['--delete-excluded=false'] if command[0] == 'sync' else []
        return subprocess.run(['rclone', command[0], *safety, *exclusions, '--exclude-from', str(filters),
                               *command[1:]], check=False).returncode


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('limit', type=int)
    parser.add_argument('source')
    parser.add_argument('explicit')
    parser.add_argument('inferred')
    parser.add_argument('report')
    parser.add_argument('command', nargs=argparse.REMAINDER)
    args = parser.parse_args()
    try:
        raise SystemExit(run(args.limit, args.source, args.explicit, args.inferred, args.report, args.command))
    except (OSError, ValueError) as error:
        parser.exit(2, f'Rclone name preflight failed: {error}\n')
