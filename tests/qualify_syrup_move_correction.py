"""Qualify a user-requested 08:00 recheck with private Git and dated market fixtures."""

import argparse
from copy import deepcopy
from datetime import datetime, time, timedelta
import json
import os
from pathlib import Path
import subprocess
import sys
from zoneinfo import ZoneInfo

from qualify_syrup_moves import fixture
from morning_report import refresh
from moves import HOME


ZONE=ZoneInfo('America/Toronto')
CUTOFF=datetime(2026,12,12,8,tzinfo=ZONE)
CALENDAR='https://example.com/exchange-calendar'


def save_holdings(script,symbols,previous):
    result=subprocess.check_output([sys.executable,str(script),'save','--expected',previous],input=json.dumps({
        'schema':'holdings/v1','holdings':[
            {'exchange':'XNYS','symbol':symbol,'currency':'USD','as_of':'2026-12-11','units':'1'}
            for symbol in symbols],
    }).encode())
    return json.loads(result)['revision']


def private_config(path,data):
    with os.fdopen(os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600),'w',encoding='utf-8') as stream:
        json.dump(data,stream)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('holdings_script',type=Path)
    parser.add_argument('evidence_directory',type=Path)
    args=parser.parse_args()
    evidence=args.evidence_directory
    evidence.mkdir(mode=0o700,exist_ok=True)
    first=save_holdings(args.holdings_script,['DEMO'],'none')
    data,_=fixture()
    demo=data['observations']['XNYS:DEMO']
    sessions=demo['calendar_sessions']
    market_zone=ZoneInfo(demo['history']['market_zone'])
    sources={CALENDAR:{'schema':'exchange-sessions/v1','exchange':'XNYS',
        'market_zone':market_zone.key,'covered_through':CUTOFF.date().isoformat(),
        'sessions':[{'session':day,'close_at':datetime.combine(
            datetime.fromisoformat(day).date(),time(16),market_zone).isoformat()} for day in sessions]}}
    settings={}
    for symbol in ('DEMO','LATE'):
        instrument='XNYS:'+symbol
        url='https://example.com/market/'+symbol
        settings[instrument]={'calendar':CALENDAR,'market_file':url}
        sources[url]={'schema':'holding-observations/v1','instrument_id':instrument,'currency':'USD',
                      'retrieved_at':CUTOFF.isoformat(),'history':deepcopy(demo['history'])}
    private_config(HOME/'syrup'/'move-sources.json',settings)

    def read(receipt):
        return json.loads(Path(receipt['report_json']).read_text(encoding='utf-8'))

    def name(receipt):
        return Path(receipt['report_json']).parent.name

    def amend(receipt):
        # Reopen the prior cutoff on a later day instead of using the latest closes.
        return refresh(CUTOFF+timedelta(days=1),ZONE,fetch=sources.__getitem__,amend=name(receipt))

    original=refresh(CUTOFF,ZONE,fetch=sources.__getitem__)
    raw=Path(original['report_json']).read_bytes()
    assert original['delivery_candidate'] and read(original)['holdings_revision']==first
    assert read(original)['results'][0]['move_pct']=='6.0100'

    series=sources[settings['XNYS:DEMO']['market_file']]
    series['retrieved_at']=(CUTOFF+timedelta(minutes=5)).isoformat()
    same=amend(original)
    assert same['amendment']=='unchanged' and same['report_json']==original['report_json']
    assert same['delivery_candidate'] is None

    prices=series['history']['sessions']
    removed=prices.pop()
    pending=amend(original)
    assert pending['amendment']=='unconfirmed' and name(pending)==name(original)
    assert pending['delivery_candidate'] is None
    prices.append(removed)
    prices[-2]['split_adjusted_close']='103.75'
    corrected=amend(original)
    current=read(corrected)
    assert corrected['amendment']=='updated' and corrected['delivery_candidate'] is None
    assert current['amends']==name(original) and current['cutoff']==read(original)['cutoff']
    assert current['results'][0]['status']=='within_threshold'
    assert 'Updated 08:00 report.' in corrected['preview']
    assert Path(original['report_json']).read_bytes()==raw
    series['retrieved_at']=(CUTOFF+timedelta(minutes=6)).isoformat()
    repeated=amend(original)
    assert repeated['amendment']=='unchanged' and repeated['report_json']==corrected['report_json']
    assert repeated['delivery_candidate'] is None

    prices[-2]['split_adjusted_close']='104.25'
    from_original=amend(original)
    from_amendment=amend(corrected)
    assert from_original['amendment']==from_amendment['amendment']=='updated'
    assert name(from_original)!=name(corrected) and name(from_amendment)!=name(corrected)
    for result,prior in ((from_original,original),(from_amendment,corrected)):
        report=read(result)
        assert report['amends']==name(prior)
        assert report['results'][0]['previous_close']=='104.25'
        assert report['results'][0]['status']=='within_threshold'
        assert result['delivery_candidate'] is None
    assert read(corrected)['results'][0]['previous_close']=='103.75'
    series['retrieved_at']=(CUTOFF+timedelta(minutes=7)).isoformat()
    assert name(amend(original))==name(from_original)
    assert name(amend(corrected))==name(from_amendment)
    assert amend(from_amendment)['amendment']=='unchanged'

    late=save_holdings(args.holdings_script,['DEMO','LATE'],first)
    added=amend(from_amendment)
    updated=read(added)
    assert added['amendment']=='updated' and added['delivery_candidate'] is None
    assert updated['amends']==name(from_amendment) and updated['holdings_revision']==late
    assert updated['cutoff']==read(original)['cutoff']
    assert [(row['instrument_id'],row['status']) for row in updated['results']]==[
        ('XNYS:DEMO','within_threshold'),('XNYS:LATE','material')]
    assert amend(added)['amendment']=='unchanged'
    assert len(list((HOME/'syrup'/'moves').glob('*/report.json')))==5

    for stem,report in (('original-move',original),('corrected-close',corrected),
                        ('second-corrected-close',from_amendment),('late-holding-amendment',added)):
        source=Path(report['report_html'])
        evidence.joinpath(stem+'.html').write_bytes(source.read_bytes())
        evidence.joinpath(stem+'.json').write_bytes(Path(report['report_json']).read_bytes())
    print(json.dumps({'private_git':True,'original_unchanged':True,'identical_fetch_unchanged':True,
        'unconfirmed_source_preserved_original':True,'corrected_split_close_withdrew_material_move':True,
        'successive_below_threshold_corrections':True,'late_holding_amendment':True,'saved_report_count':5,'amended_scheduled_delivery_candidates':0,
        'historical_cutoff_reused':True,'synthetic_prices':True}))


if __name__=='__main__':
    main()
