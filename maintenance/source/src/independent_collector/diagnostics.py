"""Failure evidence only: explicit context, no locals, SDK dumps, or credentials."""
import re,traceback,uuid
from .common import stamp

def redact(text,secrets=()):
    text=str(text)
    for value in sorted({v for v in secrets if isinstance(v,str) and v},key=len,reverse=True):
        text=text.replace(value,'[REDACTED]')
    text=re.sub(r'\b[A-Z][12][0-9]{8}\b','[REDACTED_PERSON]',text)
    text=re.sub(r'(?i)((?:api[_ -]?key|secret(?:[_ -]?key)?|person[_ -]?id|password|token)\s*[=:]\s*)(?:\"[^\"]*\"|\x27[^\x27]*\x27|[^\s,;]+)',r'\1[REDACTED]',text)
    return text

def failure(error,stage,context,secrets=()):
    # Explicit stack frames, no source text or locals (a source line may contain a secret literal).
    def trace(e,seen):
        if id(e) in seen:return '[exception cycle]'
        seen.add(id(e));before=''
        cause=e.__cause__ or (e.__context__ if not e.__suppress_context__ else None)
        if cause:before=trace(cause,seen)+'\nDuring the above exception / explicit cause:\n'
        frames=traceback.extract_tb(e.__traceback__)
        return before+'Traceback (most recent call last):\n'+''.join(
            '  File "'+str(f.filename)+'", line '+str(f.lineno)+', in '+str(f.name)+'\n' for f in frames)+type(e).__name__+': '+str(e)
    stack=trace(error,set())
    return {'failure_id':uuid.uuid4().hex,'failed_at':stamp(),'exception_type':type(error).__name__,
            'exception_message':redact(str(error),secrets),'traceback':redact(stack,secrets),
            'failure_stage':stage,**context,'locals_included':False,'source_line_text_included':False}

def persist(record,state,metadata):
    from pathlib import Path
    from .common import atomic
    # Both evidence channels are independent; neither cleanup failure replaces the first cause.
    errors=[]
    try:atomic(Path(metadata)/('failure_'+record['failure_id']+'.json'),record)
    except Exception as e:errors.append({'sink':'file','type':type(e).__name__})
    try:state.evidence('failure_diagnostic',record)
    except Exception as e:errors.append({'sink':'metadata_DB','type':type(e).__name__})
    return errors
