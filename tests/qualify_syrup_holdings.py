"""Qualify the holdings CLI through real Git and isolated Docker homes."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import subprocess
import uuid


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('image',help='A local Maple worker image with Git and Python 3')
    parser.add_argument('--plugin',type=Path,help='Use another holdings package')
    args=parser.parse_args()
    package=args.plugin.resolve() if args.plugin else Path(__file__).resolve().parents[1]/'modules'/'maple-syrup'
    name='maple-holdings-'+uuid.uuid4().hex[:10]
    label='maple.fixture='+name
    volumes=[]

    def docker(*arguments,input_bytes=None,check=True):
        result=subprocess.run(['docker',*arguments],input=input_bytes,capture_output=True,timeout=45)
        if check and result.returncode:
            raise RuntimeError(result.stderr.decode(errors='replace').strip())
        return result

    def volume(kind):
        created=name+'-'+kind
        docker('volume','create','--label',label,created)
        volumes.append(created)
        return created

    def worker(home,shared,*command,readonly=False,input_bytes=None,check=True):
        suffix=',readonly' if readonly else ''
        return docker('run','--rm','-i','--network','none','--cap-drop','ALL',
                      '--security-opt','no-new-privileges','--user','10001:10001',
                      '--mount',f'type=volume,source={home},target=/home/maple,volume-nocopy'+suffix,
                      '--mount',f'type=volume,source={shared},target=/workspace,volume-nocopy',
                      '--mount',f'type=bind,source={package},target=/plugin,readonly',
                      '--entrypoint',command[0],args.image,*command[1:],input_bytes=input_bytes,check=check)

    def invoke(home,shared,*command,**options):
        return worker(home,shared,'python3','/plugin/skills/holdings/scripts/holdings.py',*command,**options)

    def document(units):
        return json.dumps({'schema':'holdings/v1','holdings':[
            {'exchange':'XNAS','symbol':'MAPLETEST','currency':'USD','as_of':'2026-12-13','units':units},
            {'exchange':'XTSE','symbol':'MAPLEFIX','currency':'CAD','as_of':'2026-12-13'},
        ]}).encode()

    try:
        first,second,shared=(volume(kind) for kind in ('one','two','workspace'))
        for vol in (first,second,shared):
            docker('run','--rm','--network','none','--user','0:0',
                   '--mount',f'type=volume,source={vol},target=/fixture,volume-nocopy','--entrypoint',
                   'chown',args.image,'10001:10001','/fixture')
        worker(first,shared,'git','init','--quiet','--bare','/workspace/deployment.git')
        empty=json.loads(invoke(first,shared,'read').stdout)
        assert empty=={'revision':None,'document':{'schema':'holdings/v1','holdings':[]}}
        saved=json.loads(invoke(first,shared,'save','--expected','none',
                               input_bytes=document('10.00')).stdout)
        revision=saved['revision']
        assert saved['changed'] and saved['document']['holdings'][0]['units']=='10'
        assert 'units' not in saved['document']['holdings'][1]
        retried=json.loads(invoke(first,shared,'save','--expected','none',
                                 input_bytes=document('10')).stdout)
        assert retried['revision']==revision and not retried['changed']
        with ThreadPoolExecutor(max_workers=2) as pool:
            changes=[pool.submit(invoke,first,shared,'save','--expected',revision,
                                 input_bytes=document(units),check=False)
                     for units in ('12','14')]
            results=[change.result() for change in changes]
        assert [result.returncode for result in results].count(0)==1,results
        refused=next(result for result in results if result.returncode)
        assert b'changed before this save' in refused.stderr,refused
        latest=json.loads(invoke(first,shared,'read').stdout)
        assert latest['document']['holdings'][1]==saved['document']['holdings'][1]
        assert latest['document']['holdings'][0]['units'] in ('12','14')
        failed=invoke(first,shared,'save','--expected',latest['revision'],
                      input_bytes=document('15'),readonly=True,check=False)
        assert failed.returncode!=0 and not failed.stdout,failed
        assert json.loads(invoke(first,shared,'read').stdout)==latest
        corrected=json.loads(invoke(first,shared,'save','--expected',latest['revision'],
                                    input_bytes=document('15.5')).stdout)
        assert corrected['changed'] and corrected['revision']!=latest['revision']
        assert corrected['document']['holdings'][0]['units']=='15.5'
        assert corrected['document']['holdings'][1]==latest['document']['holdings'][1]
        repeated=json.loads(invoke(first,shared,'save','--expected',corrected['revision'],
                                    input_bytes=document('15.50')).stdout)
        assert repeated['revision']==corrected['revision'] and not repeated['changed']
        assert json.loads(invoke(second,shared,'read').stdout)==empty
        minimal={'schema':'holdings/v1','holdings':[
            {'symbol':'AAPL','units':'1.5'},{'company':'Example company','units':'3'}]}
        partial=json.loads(invoke(second,shared,'save','--expected','none',
                                 input_bytes=json.dumps(minimal).encode()).stdout)
        assert partial['changed'] and partial['document']==minimal
        assert json.loads(invoke(second,shared,'read').stdout)['document']==minimal
        assert json.loads(invoke(first,shared,'read').stdout)=={
            'revision':corrected['revision'],'document':corrected['document']}
        private_git=['git','--git-dir','/home/maple/syrup/holdings.git']
        shared_git=['git','--git-dir','/workspace/deployment.git']
        for commit in (revision,latest['revision'],corrected['revision']):
            blob=worker(first,shared,*private_git,'rev-parse',commit+':holdings.json').stdout.decode().strip()
            for object_id in (commit,blob):
                assert worker(second,shared,*shared_git,'cat-file','-e',object_id,check=False).returncode==1
        assert worker(first,shared,*private_git,'rev-list','--count','refs/heads/main').stdout.strip()==b'3'
        assert not worker(first,shared,*private_git,'remote').stdout.strip()
        print(json.dumps({'saved_and_reopened':True,'optional_size_preserved':True,'duplicate_no_change':True,
                          'concurrent_single_commit':True,'read_only_write_refused':True,
                          'targeted_correction':True,'partial_facts_roundtrip':True,
                          'other_user_isolated':True,'shared_git_missing_holdings_objects':True}))
    finally:
        for vol in reversed(volumes):
            observed=json.loads(docker('volume','inspect',vol).stdout)
            assert observed[0]['Labels']['maple.fixture']==name
            docker('volume','rm',vol)


if __name__=='__main__':
    main()
