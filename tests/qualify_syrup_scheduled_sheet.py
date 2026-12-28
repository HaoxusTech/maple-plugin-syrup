"""Run the manifest preparation command via disposable cron and verify the sheet handoff.

Only the clock is accelerated. Market observations and summary text are fixtures.
This check does not exercise production schedule registration or an agent.
"""

import asyncio
from contextlib import AsyncExitStack
from datetime import datetime, time, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import shlex
import shutil
import ssl
import subprocess
import sys
import tempfile
from zoneinfo import ZoneInfo

from aiohttp import web
from maple.audit_latch import AuditLatch
from maple.web_read import WebReadRelay


class Audit:
    def __init__(self):
        self.events = []

    async def record(self, kind, payload):
        self.events.append(kind)


async def prepare(root, args):
    # Never edit a user's crontab. This file exists only inside the disposable image.
    path = Path('/etc/cron.d/maple-sheet-fixture')
    result = root/'prepared'
    env = ['env', 'MAPLE_WEB_SOCKET='+str(root/'web.sock'), 'MAPLE_INKBOX_UID=0',
           'PYTHONPATH='+os.environ['PYTHONPATH']]
    command = shlex.join([*env, *args])
    with path.open('x') as stream:
        stream.write(f'* * * * * root {command} > {result}.tmp 2>&1; mv {result}.tmp {result}\n')
    try:
        path.chmod(0o644)
        cron = await asyncio.create_subprocess_exec('/usr/sbin/cron', '-f')
        try:
            async with asyncio.timeout(75):
                while not result.exists():
                    assert cron.returncode is None
                    await asyncio.sleep(.2)
            return json.loads(result.read_text())
        finally:
            if cron.returncode is None:
                cron.terminate()
            await cron.wait()
    finally:
        path.unlink()


SKILL='skills/holding-sheet'
SCRIPTS=Path(__file__).resolve().parents[1]/'modules'/'maple-syrup'/SKILL/'scripts'


async def main():
    if (os.environ.get('MAPLE_MORNING_TEST_FIXTURE')!='1' or os.getuid()!=0
            or not Path('/.dockerenv').exists()):
        raise RuntimeError('Use a disposable cron fixture as root.')
    home=Path('/home/maple')
    assert not (home/'syrup').exists()
    now=datetime.now(timezone.utc)
    offset=(8-now.hour+12)%24-12
    zone=ZoneInfo(f'Etc/GMT{-offset:+d}' if offset else 'UTC')
    today=now.astimezone(zone).date()
    cutoff=datetime.combine(today,time(6),tzinfo=zone).astimezone(timezone.utc)
    saved=home/'syrup'/'sheets'/today.isoformat()
    holdings={'schema':'holdings/v1','holdings':[
        {'exchange':'XTSE','symbol':symbol,'currency':'CAD','as_of':today.isoformat(),'units':'12.5'}
        for symbol in ('DEMO','QUIET')]}
    revision=json.loads(subprocess.check_output(
        [sys.executable,os.environ['MAPLE_FIXTURE_HOLDINGS_SCRIPT'],'save','--expected','none'],
        input=json.dumps(holdings).encode()))['revision']
    price={'status':'observed','value':'105','unit':'CAD','basis':'completed_close',
           'as_of':(cutoff-timedelta(hours=40)).isoformat(),'retrieved_at':now.isoformat(),
           'source':'https://example.com/syrup-sheet-price'}
    previous={**price,'value':'110','as_of':(cutoff-timedelta(hours=38)).isoformat()}
    subprocess.run([sys.executable,str(SCRIPTS/'sheet.py'),'publish','--revision',revision,
                    '--cutoff',(cutoff-timedelta(days=1)).isoformat(),'--zone',zone.key],
                   input=json.dumps({'XTSE:DEMO':{'price':previous}}).encode(),check=True,capture_output=True)
    headlines=[{'title':title,'published_at':(cutoff-timedelta(hours=hours)).isoformat(),
                'source':'https://example.com/syrup-sheet-'+key,'summary':summary}
               for key,title,hours,summary in (
                   ('daily','Test daily update',12,'Published an operating update.'),
                   ('weekly','Test event two days earlier',48,'Announced a new distribution agreement.'),
                   ('monthly','Test event ten days earlier',240,'Reported the quarterly results.'),
                   ('annual','Test event earlier in the year',2160,'Published the annual report.'),
                   ('future','After the cutoff',-1,'This must stay out of the sheet.'))]
    market={'schema':'holding-observations/v1','instrument_id':'XTSE:DEMO','currency':'CAD',
            'through':cutoff.isoformat(),'price':price,'headlines':headlines,
            'pe':{**price,'value':'18.75','unit':'ratio','basis':'trailing_12_months'},
            'market_cap':{**price,'value':'250000000','basis':'source_reported'},
            'coverage':{'from':(cutoff-timedelta(days=400)).isoformat(),'through':cutoff.isoformat()}}
    routes={'demo':market,'quiet':{**market,'instrument_id':'XTSE:QUIET',
                                 'price':{**price,'value':'82'},'headlines':[],'coverage':None}}
    async with AsyncExitStack() as stack:
        root=Path(stack.enter_context(tempfile.TemporaryDirectory(prefix='maple-sheet-fixture-')))
        key,cert=root/'fixture.key',root/'fixture.crt'
        subprocess.run(['/usr/bin/openssl','req','-x509','-newkey','rsa:2048','-nodes',
                        '-subj','/CN=127.0.0.1','-addext','subjectAltName=IP:127.0.0.1','-days','1',
                        '-keyout',str(key),'-out',str(cert)],check=True,capture_output=True)
        os.environ['SSL_CERT_FILE']=str(cert)
        tls=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(cert,key)
        reads=[]
        async def feed(incoming):
            name=incoming.match_info['listing']
            reads.append(incoming.path_qs)
            return web.json_response(routes[name])

        app = web.Application()
        app.router.add_get('/market/{listing}',feed)
        runner = web.AppRunner(app)
        await runner.setup()
        stack.push_async_callback(runner.cleanup)
        await web.TCPSite(runner,'127.0.0.1',0,ssl_context=tls).start()
        origin = f'https://127.0.0.1:{runner.addresses[0][1]}/market/'
        config = home/'syrup'/'sheet-sources.json'
        config.write_text(json.dumps({'XTSE:'+k.upper():{'market_file':origin+k} for k in routes}))
        config.chmod(0o600)
        recorder = Audit()
        relay = WebReadRelay(AuditLatch(recorder),principal='fixture@example.org',
                            peer_uid=os.getuid(),allow_loopback_fixture=True)
        server = await relay.listen(root/'web.sock')
        stack.push_async_callback(server.wait_closed)
        stack.callback(server.close)

        plugin = Path(__file__).resolve().parents[1]
        module, = json.loads((plugin/'manifest.json').read_bytes())
        refresh, moves = module['schedules']
        assert refresh['cron'] == '0 6 * * *' and refresh['silent']
        assert moves['cron'] == '0 8 * * *' and not moves['silent']
        assert all(job['task'] for job in (refresh, moves))
        args = [sys.executable, str(SCRIPTS/'refresh.py'), '--zone', zone.key, '--prepare']
        receipt = await prepare(root,args)
        assert receipt == {'local_date':today.isoformat(),'prepared':2}, receipt
        assert reads == ['/market/demo','/market/quiet'], reads
        assert recorder.events.count('web_read_http_complete') == 2
        pending = json.loads((home/'syrup'/'pending-sheet.json').read_bytes())
        assert pending['revision'] == revision and pending['zone'] == zone.key
        assert pending['cutoff'] == cutoff.isoformat()
        subprocess.run([sys.executable,str(SCRIPTS/'sheet.py'),'publish',
                        '--revision',pending['revision'],'--cutoff',pending['cutoff'],'--zone',pending['zone']],
                       input=json.dumps(pending['observations']).encode(),check=True)
        report=json.loads((saved/'snapshot.json').read_text())
        assert report['holdings_revision']==revision and report['cutoff']==cutoff.isoformat()
        demo,quiet=report['holdings']
        assert demo['metrics']['price']=={**previous,'status':'stale','reason':'The source returned an older observation.'}
        assert quiet['metrics']['price']['status']=='observed' and quiet['metrics']['price']['value']=='82'
        assert demo['metrics']['pe']['value']=='18.75' and demo['metrics']['market_cap']['value']=='250000000'
        assert [len(window['stories']) for window in demo['news'].values()]==[1,2,3,4]
        assert all(window['coverage']=='complete' for window in demo['news'].values())
        assert all(window['coverage']=='partial' for window in quiet['news'].values())
        sheet=subprocess.check_output([sys.executable,str(SCRIPTS/'sheet.py'),'show','--day',today.isoformat()])
        assert sheet==(saved/'sheet.md').read_bytes()
        assert all('units' not in holding for holding in report['holdings'])
        assert b'12.5' not in sheet and b'110 CAD (previous observation)' in sheet and b'After the cutoff' not in sheet
        if output:=os.environ.get('MAPLE_MORNING_FIXTURE_OUTPUT'):
            shutil.copyfile(saved/'sheet.md',Path(output)/'scheduled-sheet.md')
            shutil.copyfile(saved/'snapshot.json',Path(output)/'scheduled-sheet.json')
        digest=hashlib.sha256((saved/'snapshot.json').read_bytes()).hexdigest()
        command=[sys.executable,str(SCRIPTS/'sheet.py'),'summarize','--day',today.isoformat()]
        wrong_source={'snapshot_sha256':digest,'status':'partial',
                      'summaries':[{'instrument_id':'XTSE:DEMO','window':'1 day','text':'Unsupported detail.',
                                    'sources':['https://example.com/syrup-sheet-annual']}]}
        assert subprocess.run(command,input=json.dumps(wrong_source).encode(),capture_output=True).returncode!=0
        unavailable={'snapshot_sha256':digest,'status':'unavailable','summaries':[]}
        assert subprocess.run(command,input=json.dumps(unavailable).encode(),capture_output=True).returncode==0
        failed=subprocess.check_output([sys.executable,str(SCRIPTS/'sheet.py'),'show','--day',today.isoformat()])
        assert b'The news summary could not be completed.' in failed and b'Test daily update' in failed
        summaries = [{'instrument_id':'XTSE:DEMO','window':label,
                      'text':'The issuer published an operating update.',
                      'sources':[window['stories'][0]['source']]} for label,window in demo['news'].items()]
        subprocess.run(command,input=json.dumps({'snapshot_sha256':digest,'summaries':summaries}).encode(),
                       check=True)
        enriched = subprocess.check_output([sys.executable,str(SCRIPTS/'sheet.py'),'show','--day',today.isoformat()])
        assert b'The issuer published an operating update.' in enriched
        holdings['holdings'].pop()
        subprocess.run([sys.executable,os.environ['MAPLE_FIXTURE_HOLDINGS_SCRIPT'],'save',
                        '--expected',revision],
                       input=json.dumps(holdings).encode(),check=True,capture_output=True)
        rejected=subprocess.run(command,input=(saved/'summary.json').read_bytes(),capture_output=True)
        assert rejected.returncode!=0 and b'saved holdings changed' in rejected.stderr
        print(json.dumps({'cron':'accelerated','prepared':2,'audited_reads':2,
                          'news_windows':[1,2,3,4],'published':True,'summary_readback':True,
                          'superseded_summary_refused':True,'synthetic_market':True}))


if __name__=='__main__':
    asyncio.run(main())
