"""Run deployment tools with credentials kept outside the repository."""
import argparse
import os
import subprocess
from pathlib import Path

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--file', type=Path, default=Path.home()/'.config/pickerbot/stage0.env')
parser.add_argument('command', nargs=argparse.REMAINDER)
args = parser.parse_args()
if not args.command:
    parser.error('provide a command to execute')
values = {}
for line in args.file.read_text().splitlines():
    if line.strip() and not line.lstrip().startswith('#'):
        name, separator, value = line.partition('=')
        if not separator or not name.strip().isidentifier():
            parser.error('invalid environment file entry')
        values[name.strip()] = value.strip()
environment = {**os.environ, **values,
               'WRANGLER_LOG_PATH': '/tmp/pickerbot-wrangler.log',
               'XDG_CONFIG_HOME': '/tmp/pickerbot-wrangler-config',
               'WRANGLER_SEND_METRICS': 'false'}
raise SystemExit(subprocess.run(args.command, env=environment).returncode)
