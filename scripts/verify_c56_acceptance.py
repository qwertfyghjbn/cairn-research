"""只读复核新证据：协议、预算、网络边界、源码冻结、密钥扫描和 owned 资源残留。"""
import argparse
import hashlib
import json
from pathlib import Path
import sys
from collections import Counter
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from experiments.config import canonical_bytes
from experiments.deepseek_admission import credential
from experiments.protocol.io import write_artifact_bytes
from experiments.protocol.validate import validate_run


def inspect(directory, secret):
    checks={}; details={}
    if (directory/'manifest.json').exists():
        validate_run(directory); checks['run_v1']=True
        before=json.loads((directory/'artifacts/source-identity.json').read_bytes())
        after=json.loads((directory/'artifacts/source-identity-after.json').read_bytes())
        checks['source_frozen']=before['source_tree_sha256']==after['source_tree_sha256']
    artifact=directory/'artifacts'
    if (artifact/'deepseek-egress.json').exists():
        egress=json.loads((artifact/'deepseek-egress.json').read_bytes()); ledger=egress['ledger']
        details['egress_ledger']=ledger
        checks['attempts_share_admission']=egress['attempted']==ledger['attempted']<=8
        checks['closed']=not egress['pending'] and not egress['failed'] and not ledger['pending']
        checks['fixed_endpoint']=all(r['endpoint']=='https://api.deepseek.com/chat/completions' for r in egress['records'])
        checks['input_cost_bound']=ledger['accounted_input_tokens']<=4194304 and float(ledger['accounted_cost_usd'])<=1.27
        if (artifact/'resolved-spec.json').exists():
            budget=json.loads((artifact/'resolved-spec.json').read_bytes())['budget']
            checks['configured_limits']=(ledger['attempted']<=budget['llm_calls'] and ledger['accounted_input_tokens']<=budget['input_tokens']
                and ledger['accounted_output_tokens']<=budget['output_tokens'] and float(ledger['accounted_cost_usd'])<=budget['cost_usd'])
        checks['each_attempt_reserved']=all(r.get('budget_call_id') for r in egress['records'] if r.get('request_sent'))
        from experiments.model_proxy.deepseek_bridge import freeze_request
        requests=Counter(hashlib.sha256(freeze_request(p.read_bytes())).hexdigest() for p in (artifact/'proxy').glob('*request.json'))
        sent=Counter(r['upstream_request_sha256'] for r in egress['records'] if r.get('budget_call_id'))
        legacy=Counter();legacy_alias=False
        for p in (artifact/'proxy').glob('*request.json'):
            payload=json.loads(p.read_bytes())
            if 'max_completion_tokens' in payload:
                legacy_alias=True
            payload['thinking']={'type':'disabled'}
            if payload.get('stream'):payload['stream_options']={'include_usage':True}
            legacy[hashlib.sha256(json.dumps(payload,ensure_ascii=False,separators=(',',':')).encode()).hexdigest()]+=1
        current=all(n<=requests[h] for h,n in sent.items())
        old=all(n<=legacy[h] for h,n in sent.items())
        checks['requests_bound_to_gateway']=current or old
        checks['official_output_limit']=current or not legacy_alias
        details['historical_unconverted_output_alias']=not checks['official_output_limit']
    if (artifact/'file-environment.json').exists():
        env=json.loads((artifact/'file-environment.json').read_bytes())
        checks['network_none']=all(env[r]['network_mode']=='none' for r in ('worker','gateway'))
    files=[];hits=[]
    for p in sorted(directory.rglob('*')):
        if p.is_file():
            raw=p.read_bytes()
            if secret and secret in raw:hits.append(p.relative_to(directory).as_posix())
            files.append({'path':p.relative_to(directory).as_posix(),'size':len(raw),'sha256':hashlib.sha256(raw).hexdigest()})
    checks['secret_scan']=not hits
    return {'directory':directory.as_posix(),'checks':checks,'details':details,'secrets_found':len(hits),'files':files}


def main():
    import docker
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--directory',type=Path,required=True)
    parser.add_argument('--env-file',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args()
    report=inspect(args.directory,credential(args.env_file).encode())
    client=docker.from_env(timeout=5)
    try:
        filters={'label':'cairn.experiment.component=c5-offline'}
        report['remaining']={k:[r.name for r in getattr(client,k).list(filters=filters,**({'all':True} if k=='containers' else {}))] for k in ('containers','volumes','networks')}
    finally:client.close()
    report['checks']['no_resources']=not any(report['remaining'].values())
    owner_path=args.directory/'artifacts/recovery-owner.json'
    if owner_path.exists():
        import hmac
        from experiments.runtime.recovery import RecoveryJournal,alive
        journal=RecoveryJournal(json.loads(owner_path.read_bytes())['journal'])
        report['checks']['recovery_chain']=journal.events_valid
        record=json.loads((journal.directory/'processes.json').read_bytes())
        signature=record.pop('hmac_sha256')
        report['checks']['process_record_hmac']=hmac.compare_digest(signature,hmac.new(bytes.fromhex(journal.owner['nonce']),canonical_bytes(record),hashlib.sha256).hexdigest())
        identities=[journal.owner['owner_process']]+record['identities']+[r['payload']['identity'] for r in journal.events if r['kind'] in {'process_created','watchdog_started'}]
        report['live_recorded_processes']=[r for r in identities if alive(r,boot_id=journal.owner['boot_id'])]
        report['checks']['no_processes']=not report['live_recorded_processes']
    report['status']='PASSED' if all(report['checks'].values()) else 'BLOCKED'
    write_artifact_bytes(args.output,canonical_bytes(report))
    print(canonical_bytes({'status':report['status'],'checks':report['checks']}).decode())
    return 0 if report['status']=='PASSED' else 2


if __name__=='__main__':raise SystemExit(main())
