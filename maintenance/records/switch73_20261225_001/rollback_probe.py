"""Does an older version keep fetching history on a ledger that r073 wrote? Usage: rollback_probe.py <release root>  <ledger copy>"""
import sys,json
from pathlib import Path
R=Path(sys.argv[1]);sys.path[:0]=[str(R/'src'),str(Path(__file__).resolve().parents[3]/'runtime/deps')]
from independent_collector import VERSION
from independent_collector.state import State
s=State(Path(sys.argv[2]))
print(VERSION,'original hold',s.history_review_original() is not None,'| effective hold',s.history_review())
s.close()
