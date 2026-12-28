"""Independently check a complete simulated material move through the report CLI."""

import argparse
from copy import deepcopy
from csv import DictReader
from datetime import date, datetime, timedelta
from fractions import Fraction
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import sys
from zoneinfo import ZoneInfo

MODULE=Path(__file__).resolve().parents[1]/'modules'/'maple-syrup'/'skills'/'material-moves'/'scripts'
sys.path.insert(0,str(MODULE))
from move_calc import qualifies
from morning_report import refresh
from moves import HOME, projection, read_report, recheck_report
from decimal import Decimal


def fixture():
    source='https://example.com/syrup-synthetic-data'
    cutoff='2026-12-13T08:00:00-05:00'
    instrument='XNYS:DEMO'
    calendar=[]
    day=date(2023,1,2)
    while day<=date(2026,12,11):
        if day.weekday()<5:
            calendar.append(day.isoformat())
        day+=timedelta(days=1)

    # Explicit target sessions independent of the report's month and exchange lookup.
    scenarios={
        '2023-01-09': ('105.8',{'2023-02-09':'102','2023-07-10':'108','2024-01-09':'107'}),
        '2024-02-12': ('106.1',{'2024-03-12':'104','2024-08-12':'100','2025-02-12':'103'}),
        '2025-03-10': ('106',{'2025-04-10':'109','2025-09-10':'111','2026-03-10':'112'}),
    }
    prices={'2026-12-11':'106.01'}
    indexes={session:index for index,session in enumerate(calendar)}
    for session,(end,targets) in scenarios.items():
        anchors=[(session,end),*targets.items()]
        for (first,start),(last,finish) in zip(anchors,anchors[1:]):
            offset,length=indexes[first],indexes[last]-indexes[first]
            beginning,difference=Decimal(start),Decimal(finish)-Decimal(start)
            for step in range(length+1):
                value=beginning+difference*step/length
                prices[calendar[offset+step]]=format(value,'.4f')
    history={'basis':'split_adjusted_to_last_included_session','market_zone':'America/New_York','source':source,
             'currency':'USD','sessions':[{'session':day,'split_adjusted_close':prices.get(day,'100')} for day in calendar]}
    portfolio={'schema':'holdings/v1','holdings':[
        {'instrument_id':instrument,'currency':'USD'},{'instrument_id':'XTSE:CONTROL','currency':'CAD'}]}

    def valuation(as_of,values):
        return {'as_of':as_of,'complete':True,'source':source,'positions':[
            {'instrument_id':instrument,'value':values[0],'value_currency':'CAD','sector':'Technology',
             'exposure_currency':'USD'},
            {'instrument_id':'XTSE:CONTROL','value':values[1],'value_currency':'CAD','sector':'Industrials',
             'exposure_currency':'CAD'}]}

    data={'holdings_revision':'a'*40,'holdings':portfolio,'cutoff':cutoff,'zone':'America/Toronto',
          'synthetic':True,
          'observations':{instrument:{
              'market_status':'completed','latest_session':'2026-12-11','previous_session':'2026-12-10',
              'latest_close_at':'2026-12-11T16:00:00-05:00','previous_close_at':'2026-12-10T16:00:00-05:00',
              'retrieved_at':cutoff,'calendar_source':source,'calendar_sessions':calendar,'history':history,
              'facts':[{'kind':kind,'source':source,'text':description,'observed_at':'2026-12-11T14:00:00-05:00'}
                       for kind,description in (
                           ('issuer','In this fixture the company reported stronger revenue.'),
                           ('macro','The fixture macro release came in below the prior reading.'),
                           ('sector','The fixture sector benchmark gained 1.2%.'),
                           ('peer','The fixture comparison company gained 0.8%.'))],
              'opinions':[{'publisher':'Synthetic commentary example','source':source,
                           'text':'In this example, the writer attributed the move to stronger revenue.',
                           'observed_at':'2026-12-11T17:00:00-05:00'}]},
              'XTSE:CONTROL':{'market_status':'closed','calendar_source':source}},
          'valuation':{'currency':'CAD','previous':valuation('2026-12-10T16:00:00-05:00',['60','40']),
                       'current':valuation('2026-12-11T16:00:00-05:00',['70','30'])}}
    return data,scenarios


def verify_mixed_currency(data, csv_file, output):
    cutoff=datetime.fromisoformat('2026-12-12T08:00:00-05:00')
    active=fixture()[0]['observations']['XNYS:DEMO']
    listings={}
    sources={}
    for instrument,currency in (('XNYS:DEMO','USD'),('XTSE:CONTROL','CAD')):
        exchange=instrument.split(':')[0]
        listing={'calendar':f'https://example.com/{exchange}/calendar',
                 'market_file':f'https://example.com/{exchange}/market'}
        listings[instrument]=listing
        sources[listing['calendar']]={'schema':'exchange-sessions/v1','exchange':exchange,
            'market_zone':'America/New_York','covered_through':'2026-12-12',
            'sessions':[{'session':day,'close_at':day+'T16:00:00-05:00'}
                        for day in active['calendar_sessions'][-2:]]}
        history=deepcopy(active['history'])
        history['currency']=currency
        if currency=='CAD':
            history['sessions'][-2]['split_adjusted_close']='100'
            history['sessions'][-1]['split_adjusted_close']='104'
        sources[listing['market_file']]={'schema':'holding-observations/v1','instrument_id':instrument,
            'currency':currency,'history':history,'retrieved_at':cutoff.isoformat()}
    with open(HOME/'syrup'/'move-sources.json','x',encoding='utf-8',opener=private_create) as stream:
        json.dump(listings,stream)

    csv_data=csv_file.read_bytes()
    options={'fetch':sources.__getitem__, 'reporting_currency':'CAD'}
    fx_requests=[]
    def fetch_fx(url):
        fx_requests.append(url)
        return csv_data

    saved=refresh(cutoff,ZoneInfo('America/Toronto'),fetch_fx=fetch_fx,**options)
    report=json.loads(Path(saved['report_json']).read_text(encoding='utf-8'))
    risk=report['risk']
    assert len(fx_requests)==1 and 'currency' not in fx_requests[0].lower()
    assert 'DEMO' not in fx_requests[0] and 'CONTROL' not in fx_requests[0]
    assert report['holdings_revision']==data['holdings_revision']
    assert [row['status'] for row in report['results']]==['material','within_threshold']
    assert risk['status']=='observed' and risk['currency']=='CAD'
    assert set(report['position_values'])=={'XNYS:DEMO','XTSE:CONTROL'}
    assert risk['fx']['provider']=='ECB statistics' and risk['fx']['source']==fx_requests[0]
    assert {row['name'] for row in risk['exposures'] if row['dimension']=='currency'}=={'USD','CAD'}
    position=next(row for row in risk['exposures'] if row['dimension']=='holding' and row['name']=='XNYS:DEMO')
    raw={(row['TIME_PERIOD'],row['CURRENCY']):Fraction(row['OBS_VALUE'])
         for row in DictReader(StringIO(csv_data.decode('utf-8-sig')))}
    independent=[]
    for day,usd,cad in (('2026-12-10','100','100'),('2026-12-11','106.01','104')):
        converted=Fraction(usd)*raw[day,'CAD']/raw[day,'USD']
        independent.append(100*converted/(converted+Fraction(cad)))
    for key,expected in zip(('previous_pct','current_pct','change_pp'),
                            (*independent,independent[1]-independent[0]),strict=True):
        assert abs(Fraction(position[key])-expected)<=Fraction('0.00005')

    html=Path(saved['report_html']).read_bytes()
    assert b'ECB statistics' in html and b'Units per euro' in html and b'CAD' in html
    output.joinpath('mixed-currency-report.html').write_bytes(html)
    output.joinpath('mixed-currency-report.json').write_text(json.dumps(report,indent=2),encoding='utf-8')
    assert refresh(cutoff,ZoneInfo('America/Toronto'),fetch_fx=fetch_fx,**options)==saved
    missing_latest=b'\n'.join(line for line in csv_data.splitlines()
        if not (line.startswith(b'EXR.D.USD.') and b',2026-12-11,' in line))
    partial=refresh(cutoff,ZoneInfo('America/Toronto'),fetch_fx=lambda _:missing_latest,**options)
    evidence=json.loads(Path(partial['report_json']).read_text(encoding='utf-8'))['risk']
    assert evidence['status']=='partial' and 'exposures' not in evidence
    assert evidence['coverage'][0]['missing']==[] and evidence['coverage'][1]['missing']==['XNYS:DEMO']
    return True


def private_create(path, flags):
    return os.open(path, flags, 0o600)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output',type=Path,help='A private directory for the synthetic report')
    parser.add_argument('--holdings-script',type=Path,help='Also verify publication from a private Sandbox home')
    parser.add_argument('--ecb-csv',type=Path,help='Captured ECB daily observations for December 10 and 11, 2026')
    args=parser.parse_args()
    if args.ecb_csv and not args.holdings_script:
        parser.error('--ecb-csv also needs --holdings-script')
    data,scenarios=fixture()
    raw=json.dumps(data).encode()
    args.output.mkdir(mode=0o700,exist_ok=True)
    output=subprocess.check_output([sys.executable,str(MODULE/'moves.py'),'--replay',str(args.output)],input=raw)
    receipt=json.loads(output)
    report=json.loads(Path(receipt['report_json']).read_text())
    assert report['delivery_candidate'] is None
    row=report['results'][0]
    assert row['status']=='material' and row['move_pct']=='6.0100'
    assert [event['session'] for event in row['comparisons']]==['2025-03-10','2024-02-12','2023-01-09']
    compared=0
    for event in row['comparisons']:
        start,expected=scenarios[event['session']]
        assert event['indexed_path'][0]['index']=='100.0000'
        for actual,(day,close) in zip(event['returns'],expected.items(),strict=True):
            independently=(Fraction(close)/Fraction(start)-1)*100
            assert actual['session']==day and actual['status']=='observed'
            assert abs(Fraction(actual['return_pct'])-independently)<=Fraction('0.00005')
            compared+=1
    partial=deepcopy(data)
    partial['holdings']['holdings'].append({'symbol':'FOX'})
    mixed=projection(partial,replay=True)
    assert mixed['results'][:-1]==report['results']
    assert mixed['results'][-1]['status']=='incomplete' and mixed['risk']['status']=='unavailable'
    assert compared==9 and report['results'][1]['status']=='closed'
    for input_price,expected in (('105',False),('95',False),('105.01',True),('94.99',True)):
        assert qualifies(Decimal(input_price),Decimal('100'))==expected
    # Check that retrieving the same evidence later does not change the delivery identity.
    valued=projection(data,replay=False)
    assert valued['position_values']=={'XNYS:DEMO':'70','XTSE:CONTROL':'30'}
    assert 'position_values' not in valued['risk']
    one=valued['delivery_candidate']
    data['observations']['XNYS:DEMO']['retrieved_at']='2026-12-13T08:10:00-05:00'
    two=projection(data,replay=False)['delivery_candidate']
    assert one==two
    assert any(row['dimension']=='sector' and row['name']=='Technology' and row['change_pp']=='10.0000'
               for row in report['risk']['exposures'])
    invalid_valuation,_=fixture()
    invalid_valuation['valuation']['current']['positions'][0]['value_currency']='USD'
    evidence=invalid_valuation['observations']['XNYS:DEMO']
    evidence['facts']=[fact for fact in evidence['facts'] if fact['kind']=='issuer']
    incomplete=json.loads(subprocess.check_output(
        [sys.executable,str(MODULE/'moves.py'),'--replay',str(args.output)],
        input=json.dumps(invalid_valuation).encode()))
    saved_report=json.loads(Path(incomplete['report_json']).read_text())
    assert saved_report['results'][0]['status']=='material'
    assert saved_report['results'][0]['move_pct']==row['move_pct']
    assert saved_report['risk']['status']=='unavailable'
    missing_html=Path(incomplete['report_html']).read_text(encoding='utf-8')
    assert 'No verified evidence on economic news, sector activity, similar companies.' in missing_html
    assert 'Portfolio valuations could not be verified.' in missing_html
    for valuation in (None, {}, {'currency':'CAD'}, {'currency':[]}, {'currency':'CAD','current':None}):
        invalid_valuation['valuation']=valuation
        partial=projection(invalid_valuation,replay=False)
        assert partial['risk']['status']=='unavailable'
        assert partial['delivery_candidate']['sessions']==one['sessions']
    data['valuation']['current']['positions'][1]['value']=None
    limited=projection(data,replay=True)
    assert limited['risk']['status']=='partial'
    assert limited['position_values']=={'XNYS:DEMO':'70'}
    data['observations']['XNYS:DEMO']['history']['sessions'].pop()
    assert projection(data,replay=True)['results'][0]['status']=='incomplete'
    data['observations']['XNYS:DEMO']['history']['sessions'][-1]['session']='2026-12-14'
    assert projection(data,replay=True)['results'][0]['status']=='incomplete'
    assert json.loads(subprocess.check_output(
        [sys.executable,str(MODULE/'moves.py'),'--replay',str(args.output)],input=raw))==receipt
    private_publication=False
    mixed_currency=False
    if args.holdings_script:
        data,_=fixture()
        original=data['holdings']
        document={'schema':original['schema'],'holdings':[
            {'exchange':row['instrument_id'].split(':')[0],'symbol':row['instrument_id'].split(':')[1],
             'currency':row['currency'],'as_of':'2026-12-11','units':'1'} for row in original['holdings']]}
        stored=subprocess.check_output([sys.executable,str(args.holdings_script),
                                        'save','--expected','none'],
                                       input=json.dumps(document).encode())
        data['holdings_revision']=json.loads(stored)['revision']
        saved=json.loads(subprocess.check_output([sys.executable,str(MODULE/'moves.py')],
                                                input=json.dumps(data).encode()))
        first=Path(saved['report_json'])
        old=json.loads(first.read_text())
        assert old['holdings_revision']==data['holdings_revision'] and old['delivery_candidate']
        same=json.loads(subprocess.check_output([sys.executable,str(MODULE/'moves.py')],
                                                input=json.dumps(data).encode()))
        assert same==saved
        # Correct both amounts proportionally. Alert percentages and evidence stay identical.
        directory=first.parent.parent
        for multiple in (2,3):
            adjusted=deepcopy(data)
            for item in adjusted['valuation']['current']['positions']:
                item['value']=str(int(item['value'])*multiple)
            revised=projection(adjusted,replay=False)
            assert revised['delivery_candidate']==old['delivery_candidate']
            path,state,_=recheck_report(directory,first.parent.name,old,revised)
            assert state=='updated' and path!=first.parent
            checked=read_report(directory,path.name)
            assert checked['position_values']=={'XNYS:DEMO':str(70*multiple),'XTSE:CONTROL':str(30*multiple)}
            assert checked['delivery_candidate'] is None and checked['amends']==first.parent.name
            assert recheck_report(directory,first.parent.name,old,revised)[:2]==(path,'unchanged')
            assert recheck_report(directory,path.name,checked,revised)[:2]==(path,'unchanged')
        assert json.loads(first.read_text())==old
        data['observations']['XNYS:DEMO']['history']['sessions'][-1]['split_adjusted_close']='106.40'
        correction=json.loads(subprocess.check_output([sys.executable,str(MODULE/'moves.py')],
                                                      input=json.dumps(data).encode()))
        assert correction['report_json']!=saved['report_json']
        assert json.loads(first.read_text())==old
        changed=json.loads(Path(correction['report_json']).read_text())
        assert changed['delivery_candidate']['sessions']==old['delivery_candidate']['sessions']
        assert changed['delivery_candidate']['evidence_sha256']!=old['delivery_candidate']['evidence_sha256']
        private_publication=True
        if args.ecb_csv:
            mixed_currency=verify_mixed_currency(data,args.ecb_csv,args.output)
    print(json.dumps({**receipt,'independently_checked_forward_returns':compared,
                      'threshold_cases':4,'synthetic':True,'private_publication':private_publication,
                      'incomplete_report_html':incomplete['report_html'],'mixed_currency_estimate':mixed_currency}))


if __name__=='__main__':
    main()
