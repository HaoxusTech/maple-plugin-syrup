"""Qualify the sheet CLI against the private holdings CLI in a disposable worker."""

import argparse
from datetime import date
import json
import os
from pathlib import Path
import subprocess
import sys
from zoneinfo import ZoneInfo

sys.path.insert(0,str(Path('/sheets/skills/holding-sheet/scripts')))
from av_daily import daily_history, sheet_price
from market_rows import timestamp, window_starts
from refresh import SEC_LISTINGS, collect, refresh, scheduled_cutoff, sec_listings
from sec_recent import recent_filings


def call(path,*args,body=None,check=True):
    return subprocess.run([sys.executable,path,*args],input=json.dumps(body).encode() if body is not None else b'',
                          capture_output=True,check=check,timeout=40)


def verify_filing_topics():
    cutoff=timestamp('2026-12-13T06:00:00-05:00')
    rows=['8-K','10-Q/A','8-K','10-K','8-K','8-K']
    recent={'form':rows,'acceptanceDateTime':[
        '2026-12-12T15:00:00Z','2026-12-11T15:00:00Z','2026-12-09T15:00:00Z',
        '2026-12-09T15:00:00Z','unverified timestamp','2026-12-14T15:00:00Z'],
        'accessionNumber':[f'0000051143-26-{i:06d}' for i in range(len(rows))],
        'primaryDocument':['report.htm']*len(rows),
        'items':['2.02,2.02,9.01,5.07','','9.01','','2.02','2.02'],
        'reportDate':['','2026-09-30','','2026-12-31','','']}
    issuer={'cik':51143,'tickers':['IBM'],'filings':{'recent':recent}}
    reports=recent_filings(issuer,cik='0000051143',symbol='IBM',cutoff=cutoff)['headlines']
    assert len(reports)==4
    assert reports[0]['summary']=='Topics listed in the filing: operating results and financial condition; shareholder voting results.'
    assert reports[1]['title']=='IBM filed Form 10-Q/A · Amended quarterly report'
    assert reports[1]['summary']=='Financial reporting period ended 2026-09-30.'
    assert reports[2]['summary'] is None and reports[3]['summary'] is None
    recent['items']=['2.02']
    assert recent_filings(issuer,cik='0000051143',symbol='IBM',cutoff=cutoff)['headlines'][0]['summary'] is None


def main():
    verify_filing_topics()
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--sec-input',type=Path)
    parser.add_argument('--preview',action='store_true')
    args=parser.parse_args()
    holdings='/holdings/skills/holdings/scripts/holdings.py'
    sheet='/sheets/skills/holding-sheet/scripts/sheet.py'
    portfolio={'schema':'holdings/v1','holdings':[
        {'exchange':'XNYS','symbol':'IBM','currency':'USD','as_of':'2026-12-13'},
        {'exchange':'XTSE','symbol':'FIXTURE','currency':'CAD','as_of':'2026-12-13','units':'12'},
    ]}
    revision=json.loads(call(holdings,'save','--expected','none',
                             body=portfolio).stdout)['revision']
    close='2026-12-11T16:00:00-05:00'
    cutoff='2026-12-13T06:00:00-05:00'
    source='https://example.com/qualification'
    daily={'Meta Data':{'2. Symbol':'IBM','5. Time Zone':'US/Eastern'},'Time Series (Daily)':{
        '2026-12-10':{'4. close':'200','5. adjusted close':'94','8. split coefficient':'1.0'},
        '2026-12-11':{'4. close':'101','5. adjusted close':'101','8. split coefficient':'2.0'},
        '2026-12-14':{'4. close':'75','5. adjusted close':'75','8. split coefficient':'1.0'},
    }}
    history=daily_history(daily,provider_symbol='IBM',through=date.fromisoformat('2026-12-11'),source=source)
    assert history['sessions'][0]['split_adjusted_close']=='100'
    assert len(history['sessions'])==2
    quote=sheet_price(history,close_time=close,retrieved_at=cutoff,currency='USD')
    fixture_stories=[
        {'source':source+'/one','published_at':'2026-12-12T15:13:00Z','title':'Synthetic issuer update',
         'summary':'One sample update for verification.','event_key':'event-1'},
        {'source':source+'/same-event','published_at':'2026-12-12T14:10:00Z','title':'Duplicate event',
         'event_key':'event-1'},
        {'source':source+'/older','published_at':'2026-12-04T12:00:00Z','title':'Older test news'},
    ]
    if args.sec_input:
        sec=json.loads(args.sec_input.read_text())
        official=recent_filings(sec,cik='0000051143',symbol='IBM',cutoff=timestamp(cutoff))['headlines']
        assert official and all(item['source'].startswith('https://www.sec.gov/') for item in official)
    else:
        official=[]
    data={'XNYS:IBM':{'price':quote,
                      'pe':{**quote,'value':'10','unit':'ratio','basis':'trailing_12_months'},
                      'market_cap':{**quote,'value':'1000','basis':'source_reported'},
                      'headlines':fixture_stories+official},
          'XTSE:FIXTURE':{'coverage':{'from':'2025-12-12T00:00:00Z','through':cutoff}}}

    def publish(at,evidence,*,check=True):
        return call(sheet,'publish','--zone','America/Toronto','--cutoff',at,'--revision',revision,
                    body=evidence,check=check)

    wrong_currency={'XNYS:IBM':{'price':{**quote,'unit':'CAD'}}}
    assert publish(cutoff,wrong_currency,check=False).returncode!=0
    assert call(sheet,'show',check=False).returncode!=0
    assert json.loads(publish(cutoff,data).stdout)=={'local_date':'2026-12-13','holdings':2}
    assert json.loads(publish(cutoff,data).stdout)['local_date']=='2026-12-13'
    published=json.loads(call(sheet,'show','--format','json').stdout)
    ibm,fixture=published['holdings']
    assert ibm['metrics']['price']['value']=='101'
    assert ibm['metrics']['pe']['value']=='10' and ibm['metrics']['market_cap']['value']=='1000'
    one_day=ibm['news']['1 day']['stories']
    assert sum(item['source'].startswith(source) for item in one_day)==1
    assert ibm['news']['1 day']['coverage']=='partial'
    assert fixture['news']['1 day']=={'from_exclusive':'2026-12-12T11:00:00+00:00',
        'through_inclusive':'2026-12-13T11:00:00+00:00','coverage':'complete','stories':[]}
    assert 'units' not in fixture
    assert b'Coverage incomplete' in call(sheet,'show').stdout and b'101 USD' in call(sheet,'show').stdout
    assert publish('2026-12-14T06:00:00-05:00',{}).returncode==0
    later=json.loads(call(sheet,'show','--format','json').stdout)
    assert later['holdings'][0]['metrics']['price']['status']=='stale'
    assert later['holdings'][0]['metrics']['price']['as_of']==ibm['metrics']['price']['as_of']
    assert publish(cutoff,data,check=False).returncode!=0
    portfolio['holdings'].pop()
    call(holdings,'save','--expected',revision,body=portfolio)
    assert publish('2026-12-15T06:00:00-05:00',{},check=False).returncode!=0
    local=ZoneInfo('America/Toronto')
    windows=window_starts(timestamp('2024-03-31T06:00:00-04:00'),local)
    assert windows['1 month'].astimezone(local).isoformat()=='2024-02-29T06:00:00-05:00'
    spring=window_starts(timestamp('2026-03-08T06:00:00-04:00'),local)
    fall=window_starts(timestamp('2026-11-01T06:00:00-05:00'),local)
    assert spring['1 day'].astimezone(local).hour==5 and fall['1 day'].astimezone(local).hour==7
    # Use the scheduled publisher, including its exact private holdings read
    # and late 06:00 cutoff. The fetch fixture emulates only the public sources.
    at=timestamp('2026-12-15T08:30:00-05:00')
    assert scheduled_cutoff(at,local)==timestamp('2026-12-15T06:00:00-05:00')
    assert scheduled_cutoff(timestamp('2026-03-08T07:00:00-04:00'),local)==timestamp('2026-03-08T10:00:00Z')
    directory={'fields':['cik','name','ticker','exchange'],
               'data':[[51143,'International Business Machines','IBM','NYSE'],
                       [1,'Ambiguous issuer','AMB','NYSE'],[2,'Different issuer','AMB','NYSE']]}
    assert ('AMB','NYSE') not in sec_listings(directory)
    market_file=source+'/market.json'
    config=Path('/home/maple/syrup/sheet-sources.json')
    config.write_text(json.dumps({'XNYS:IBM':{'market_file':market_file,'sec_cik':'auto'}}))
    issuer_url='https://data.sec.gov/submissions/CIK0000051143.json'
    fixture_sec={'cik':51143,'tickers':['IBM'],'exchanges':['NYSE'],'filings':{'recent':{
        'form':['8-K'],'acceptanceDateTime':['2026-12-12T14:00:00Z'],
        'accessionNumber':['0000051143-26-000001'],'primaryDocument':['report.htm']}}}
    apple_url='https://data.sec.gov/submissions/CIK0000320193.json'
    apple_directory={**directory,'data':[[320193,'Apple','AAPL','Nasdaq']]}
    apple_recent={**fixture_sec['filings']['recent'],'accessionNumber':['0000320193-26-000001']}
    apple_issuer={**fixture_sec,'cik':320193,'tickers':['AAPL'],'exchanges':['Nasdaq'],
                  'filings':{'recent':apple_recent}}
    sources={SEC_LISTINGS:apple_directory,apple_url:apple_issuer}
    segment=collect({'XNGS:AAPL':'USD'},{'XNGS:AAPL':{'sec_cik':'auto'}},cutoff=timestamp(cutoff),zone=local,fetch=sources.__getitem__)
    assert segment['XNGS:AAPL']['headlines'] and segment['XNGS:AAPL']['price']['status']=='unavailable'
    sources[apple_url]={**apple_issuer,'exchanges':['NYSE']}
    wrong=collect({'XNGS:AAPL':'USD'},{'XNGS:AAPL':{'sec_cik':'0000320193'}},
                  cutoff=timestamp(cutoff),zone=local,fetch=sources.__getitem__)
    assert not wrong['XNGS:AAPL']['headlines']
    requests=[]

    def source_fetch(url):
        requests.append(url)
        if url==market_file:
            return {'schema':'holding-observations/v1','instrument_id':'XNYS:IBM','currency':'USD',
                    'through':'2026-12-15T11:00:00Z','price':quote,
                    'pe':{**data['XNYS:IBM']['pe'],'status':'stale','reason':'No fresh earnings figure at source.'},
                    'market_cap':{**data['XNYS:IBM']['market_cap'],'unit':'CAD'}}
        if url==SEC_LISTINGS:
            return directory
        assert url==issuer_url
        return sec if args.sec_input else fixture_sec

    scheduled=refresh(at,local,fetch=source_fetch)
    assert requests==[market_file,SEC_LISTINGS,issuer_url]
    ibm=scheduled['holdings'][0]
    assert scheduled['cutoff']=='2026-12-15T11:00:00+00:00'
    assert scheduled['holdings_revision']!=revision
    assert ibm['metrics']['price']['value']=='101'
    assert ibm['metrics']['pe']['status']=='stale' and ibm['metrics']['pe']['reason']=='No fresh earnings figure at source.'
    assert ibm['metrics']['market_cap']['status']=='stale' and ibm['metrics']['market_cap']['unit']=='USD'
    assert all(window['coverage']=='partial' for window in ibm['news'].values())
    assert any(item['source'].startswith('https://www.sec.gov/') for item in ibm['news']['1 year']['stories'])
    assert 'units' not in ibm and 'sheet-sources.json' not in str(scheduled)
    assert json.loads(call(sheet,'show','--format','json').stdout)==scheduled
    later_refresh=refresh(timestamp('2026-12-16T08:00:00-05:00'),local,fetch=source_fetch)
    assert later_refresh['holdings'][0]['metrics']['price']['status']=='stale'
    assert later_refresh['holdings'][0]['metrics']['price']['as_of']==quote['as_of']
    # Ordinary shorthand from the chat tool plus an ambiguous listing.
    revision=json.loads(call(holdings,'read').stdout)['revision']
    partial={'schema':'holdings/v1','holdings':[
        {'company':'IBM','symbol':'IBM','units':'3'},
        {'company':'Apple','symbol':'AAPL','units':'2.5'},
        {'symbol':'DUAL','units':'4'}]}
    call(holdings,'save','--expected',revision,body=partial)
    index=[dict(symbol=ticker,exchange=exchange,currency='USD')
           for ticker,exchange in [('IBM','XNYS'),('AAPL','XNAS'),('DUAL','XNAS'),('DUAL','XNYS')]]
    (config.parent/'listings.json').write_text(json.dumps(index))
    when=timestamp('2026-12-17T06:00:00-05:00')
    prepared=refresh(when,local,fetch=source_fetch,prepare=True)
    assert prepared['prepared']==2
    pending=json.loads((config.parent/'pending-sheet.json').read_bytes())
    assert set(pending['listings'])=={'XNYS:IBM','XNAS:AAPL'}
    call(sheet,'publish','--revision',pending['revision'],'--zone',pending['zone'],
         '--cutoff',pending['cutoff'],body=pending['observations'])
    published=json.loads(call(sheet,'show','--format','summary-input').stdout)
    assert published['unresolved']==['DUAL']
    assert json.loads(call(holdings,'read').stdout)['document']==partial
    stories=[(row['instrument_id'],label,window['stories'][0]['source'])
             for row in published['holdings'] for label,window in row['news'].items() if window['stories']]
    assert stories
    result={'snapshot_sha256':published['snapshot_sha256'],'summaries':[
        dict(instrument_id=instrument,window=label,text='Filing received.',sources=[url])
        for instrument,label,url in stories]}
    receipt=json.loads(call(sheet,'summarize','--day',published['local_date'],body=result).stdout)
    assert receipt=={'status':'partial','summaries':len(stories)}
    assert json.loads(call(sheet,'show','--format','json').stdout)['summary_status']=='partial'
    if args.preview:
        print('> Qualification example. Holdings, prices, P/E, and market cap are synthetic. SEC filing links are real.')
        print()
        print(call(sheet,'show','--day','2026-12-13').stdout.decode(),end='')
        return
    print(json.dumps({'mixed_holdings':True,'summary_readback':True,'holdings_to_sheet':True,'split_only_history':True,'news_windows':True,
                      'stale_carry_forward':True,'duplicate_run_unchanged':True,'superseded_rejected':True,
                      'scheduled_cutoff_publication':True,'real_sec_filing_count':len(official),'timezone':os.environ.get('TZ','America/Toronto')}))


if __name__=='__main__':
    main()
