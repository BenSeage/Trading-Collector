"""Standalone CLI bootstrap; does not reference Trading Engine, RT002 or Web."""
from pathlib import Path
import sys
HERE=Path(__file__).resolve().parent
sys.dont_write_bytecode=True
sys.path[:0]=[str(HERE/'src'),str(HERE.parents[1])]
if __name__=='__main__':
    from independent_collector.cli import main
    try:main()
    except Exception as error:
        print('COLLECTOR BLOCKED: '+(str(error) if isinstance(error,(ValueError,RuntimeError)) else type(error).__name__))
        raise SystemExit(1)
