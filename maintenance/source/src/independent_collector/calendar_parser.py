"""Strict TAIFEX annual PDF grid adapter. A changed layout fails, never guesses weekdays."""
from pathlib import Path
from datetime import date,datetime,timedelta
from html.parser import HTMLParser
import calendar as civil_calendar
import re,xml.etree.ElementTree as ET
from .common import digest,file_sha

PARSER_VERSION='TAIFEX_PDF_GRID_001-r001'
ORIGIN='https://www.taifex.com.tw'

class Text(HTMLParser):
    def __init__(self):super().__init__();self.parts=[]
    def handle_data(self,data):self.parts.append(data)

def plain(raw):
    p=Text();p.feed(raw.decode('utf-8'));return re.sub(r'\s+',' ',' '.join(p.parts))

def rule_evidence(documents):
    for name in ('tx_rules.html','tmf_rules.html'):
        t=plain(documents[name])
        for fragment in ('上午8:45~下午1:45','上午8:45~下午1:30','下午3:00~次日上午5:00','最後交易日無盤後交易時段'):
            if fragment not in t:raise ValueError('official_rule_format_changed:'+fragment)
    night=plain(documents['night_rules.html'])
    if '盤後交易時段之交易屬於次一一般交易時段' not in night or '15:00~次日05:00' not in night:raise ValueError('night_trading_day_rule_unverified')
    return {'day':['08:45:00','13:45:00'],'expiry_close':'13:30:00','night':['15:00:00','05:00:00'],
            'night_trading_date':'next explicitly open civil date, not weekday inference','expiry_dates':'annual PDF full green date cells, not third-Wednesday arithmetic'}

def clusters(values,tolerance=.8):
    groups=[]
    for v in sorted(values):
        if not groups or abs(v-sum(groups[-1])/len(groups[-1]))>tolerance:groups.append([v])
        else:groups[-1].append(v)
    return [sum(g)/len(g) for g in groups]

def parse_annual(path,year,dependency_path):
    import sys
    if dependency_path:sys.path.insert(0,str(dependency_path))
    import pymupdf
    if pymupdf.VersionBind!='1.27.1':raise ValueError('PDF_parser_version_changed')
    with pymupdf.open(path) as document:
        if len(document)!=2:raise ValueError('annual_PDF_page_count_changed')
        page=document[0]
        if abs(page.rect.width-595.2)>1 or abs(page.rect.height-841.68)>1:raise ValueError('annual_PDF_layout_changed')
        if str(year-1911) not in page.get_text():raise ValueError('annual_PDF_year_unverified')
        spans=[s for b in page.get_text('dict')['blocks'] if 'lines' in b for line in b['lines'] for s in line['spans']]
        numbers=[s for s in spans if s['text'].strip().isdigit() and 1<=int(s['text'])<=31 and s['font']=='TimesNewRomanPSMT' and 6<s['size']<8]
        expected=(date(year+1,1,1)-date(year,1,1)).days
        if len(numbers)!=expected:raise ValueError('annual_PDF_date_count')
        xs=clusters([(s['bbox'][0]+s['bbox'][2])/2 for s in numbers],1.8)
        ys=clusters([(s['bbox'][1]+s['bbox'][3])/2 for s in numbers if s['text'].strip()=='1'],1.8)
        if len(xs)!=21 or len(ys)!=4:raise ValueError('annual_PDF_grid_changed')
        fills=[d for d in page.get_drawings() if d.get('fill')]
        rows={};expiry=[]
        for span in numbers:
            x=(span['bbox'][0]+span['bbox'][2])/2;y=(span['bbox'][1]+span['bbox'][3])/2
            column=min(range(21),key=lambda i:abs(xs[i]-x))//7
            band=max(i for i in range(4) if ys[i]<=y+1.8);month=band*3+column+1;day=int(span['text'])
            key=date(year,month,day).isoformat()
            if key in rows:raise ValueError('duplicate_or_misassigned_PDF_date')
            colors=[tuple(round(v,2) for v in d['fill']) for d in fills if d['rect'].contains(pymupdf.Point(x,y))]
            closed=(1.0,.6,1.0) in colors
            exp=any(abs(c[0]-.57)<.02 and abs(c[1]-.82)<.02 and abs(c[2]-.31)<.02 for c in colors)
            if closed and exp:raise ValueError('annual_PDF_conflicting_day_classification')
            rows[key]={'date':key,'open':not closed,'monthly_expiry':exp,'PDFPoint':[round(x,3),round(y,3)],'PDFPage':1}
            if exp:expiry.append(key)
        for month in range(1,13):
            found=[r for d,r in rows.items() if d.startswith(f'{year}-{month:02}')]
            if len(found)!=civil_calendar.monthrange(year,month)[1] or sum(r['monthly_expiry'] for r in found)!=1:raise ValueError('annual_PDF_month_incomplete')
        return {'year':year,'days':rows,'monthly_expiries':expiry,'PDFSHA256':file_sha(path),'ParserVersion':PARSER_VERSION}

def relevant_notices(raw):
    if b'<!DOCTYPE' in raw.upper() or b'<!ENTITY' in raw.upper():raise ValueError('RSS_DTD_forbidden')
    tree=ET.fromstring(raw)
    if tree.tag!='rss' or tree.find('./channel/title') is None:raise ValueError('official_RSS_format_changed')
    out=[]
    for item in tree.findall('./channel/item'):
        title=item.findtext('title','').strip()
        if re.search('休市|停止交易|交易時段|交易時間|颱風|天災|地震|開休市|開盤|收盤|暫停|恢復交易|延長|提早|延後',title):
            value={'title':title,'published':item.findtext('pubDate','').strip(),'link':item.findtext('link','').strip()}
            out.append({**value,'NoticeId':digest(value)})
    return out

def compile_calendar(annuals,rules,source_records):
    days={}
    for annual in annuals:
        overlap=set(days)&set(annual['days'])
        if overlap:raise ValueError('annual_coverage_overlap')
        days.update(annual['days'])
    keys=sorted(days)
    if not keys:raise ValueError('no_official_dates')
    # Every CIVIL date must be explicitly represented. No weekday fills are permitted.
    if (date.fromisoformat(keys[-1])-date.fromisoformat(keys[0])).days+1!=len(keys):raise ValueError('official_calendar_gap')
    opens=[d for d in keys if days[d]['open']];sessions=[]
    for i,d in enumerate(opens):
        exp=days[d]['monthly_expiry'];end=d+'T13:45:00+08:00'
        sessions.append({'session_id':d+'-day','trading_date':d,'kind':'day','start':d+'T08:45:00+08:00','end':end,
                         'end_by_contract_month':{d[:7].replace('-',''):d+'T13:30:00+08:00'} if exp else {}})
        if i+1<len(opens):
            finish=(date.fromisoformat(d)+timedelta(days=1)).isoformat()+'T05:00:00+08:00'
            sessions.append({'session_id':opens[i+1]+'-night','trading_date':opens[i+1],'kind':'night','start':d+'T15:00:00+08:00','end':finish,
                             'excluded_contract_months':[d[:7].replace('-','')] if exp else []})
    sessions.sort(key=lambda s:s['start'])
    identity=digest({'sessions':sessions,'sources':[{'url':s['url'],'sha256':s['sha256']} for s in source_records],'parser':PARSER_VERSION})
    value={'version':'TAIFEX-'+identity[:20],'timezone':'Asia/Taipei','sessions':sessions,'no_weekday_or_expiry_inference':True,
           'official_holidays':[d for d in keys if not days[d]['open']],'historical_denominator_qualified':False,
           'qualification':'explicit annual PDF dates/colors + official contract/night rules; source completeness remains UNKNOWN',
           'ParserVersion':PARSER_VERSION,'Sources':[{'url':s['url'],'sha256':s['sha256']} for s in source_records],
           'CoverageStart':sessions[0]['start'],'CoverageEnd':max(s['end'] for s in sessions),'rules':rules,
           'first_official_date_night_unqualified':opens[0],'last_official_date_next_night_unknown':opens[-1]}
    proof={'SchemaVersion':'historical_schedule_coverage_v1','PrimaryCalendarSHA256':digest(value),
           'coverage':[{'start':value['CoverageStart'],'end':value['CoverageEnd'],'session_list_complete':True,'sessions_sha256':digest(sessions),
                        'evidence':{'ParserVersion':PARSER_VERSION,'source_sha256':[s['sha256'] for s in source_records],'all_civil_dates_explicit':True}}]}
    return value,proof,days
