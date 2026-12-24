"""Closed Runs whose failed archive may be redone once. Exact Runs only, never a pattern."""
REDO={r['run_id']:r for r in (
    # Exceeded the fixed 1800 s limit on 2026-12-24.
    {'run_id':'IMDC_R063_BOOT_20261223T000414Z_ca1cd355','DatabaseId':'33227b56-f47e-4ed2-a980-3b151bc85df4','ClosureSHA256':'82373484d8fcb2aeaa396f2a700b1e9be212764942d2b6b3b0c268e4fd0693a3'},
    # Its WAL was still in use when it closed on 2026-12-24. The redo merges the WAL first.
    {'run_id':'IMDC_R066_20261224T003400Z_8d1cbacd','DatabaseId':'0b592e06-36a3-47a5-8840-f0e008c88378','ClosureSHA256':'3e9ff4301674a418f4bf703c14fed7f29930f8573f52674345c6f5a1c39779c3'},
)}
