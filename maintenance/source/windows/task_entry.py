"""Fixed action of the four Windows tasks. It runs the release named by the central registry.

The task text never names a release, so an update does not touch the tasks and Windows does not
ask for the password again. Later releases must keep this file's location and arguments."""
import json
from pathlib import Path
import runpy
import sys

HERE = Path(__file__).resolve().parent
REGISTRY = HERE / 'collector-current.json'
SCRIPTS = {'boot': 'boot_collector.py', 'start': 'manual_background.py',
           'recovery': 'recovery_watchdog.py', 'close': 'scheduled_close.py'}


def main():
    name, *rest = sys.argv[1:]
    registry = json.loads(REGISTRY.read_text(encoding='utf-8'))
    root = Path(registry['collector_root']).resolve()
    if root != HERE.parents[1] / 'releases' / registry['version']:
        raise SystemExit('collector_root_outside_releases')
    script = root / 'windows' / SCRIPTS[name]
    # The release must import its own modules, not the copies beside this file.
    sys.path[0] = str(script.parent)
    sys.argv = [str(script), *(['--scheduled'] if name == 'close' else ['--registry', str(REGISTRY)]), *rest]
    runpy.run_path(str(script), run_name='__main__')


if __name__ == '__main__':
    main()
