"""三项验收独立只读总核验，包括早期失败轮；不重写旧证据。"""
import argparse
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import sys
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT));sys.path.insert(0,str(ROOT/'scripts'))
from verify_c56_acceptance import inspect
from experiments.config import canonical_bytes
from experiments.deepseek_admission import credential
from experiments.model_proxy.deepseek_contract import require_admission
from experiments.protocol.io import write_artifact_bytes


def main():
    import docker,hmac
    from experiments.runtime.recovery import RecoveryJournal,alive
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--directory',type=Path,required=True)
    parser.add_argument('--env-file',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args();secret=credential(args.env_file).encode()
    directories=sorted(p.parent.parent for p in args.directory.rglob('artifacts/deepseek-egress.json'))
    report={'status':'BLOCKED','current_admission':require_admission(),'runs':[], 'remaining':{}, 'live_recorded_processes':[]}
    totals={'upstream_attempted':0,'known_input_tokens':0,'known_output_tokens':0,'unknown_usage_calls':0,
            'known_tariff_cost_usd':Decimal(0),'retained_cost_reservation_usd':Decimal(0),
            'historical_additional_cost_upper_bound_usd':Decimal(0),
            'retained_input_tokens':0,'retained_output_tokens':0,'invoice_cost_usd':None}
    for directory in directories:
        row=inspect(directory,secret);name=directory.relative_to(args.directory).as_posix()
        per=args.output.parent/(args.output.stem+'-'+name.replace('/','-')+'.json')
        write_artifact_bytes(per,canonical_bytes(row))
        egress=json.loads((directory/'artifacts/deepseek-egress.json').read_bytes());ledger=egress['ledger']
        totals['upstream_attempted']+=egress['attempted']
        for key in ('known_input_tokens','known_output_tokens','unknown_usage_calls'):totals[key]+=ledger[key]
        totals['known_tariff_cost_usd']+=Decimal(ledger['known_cost_usd'])
        totals['retained_cost_reservation_usd']+=Decimal(ledger['retained_cost_reservation_usd'])
        for call in ledger['calls']:
            if call['usage'] is None:
                totals['retained_input_tokens']+=call['reservation']['input_tokens']
                totals['retained_output_tokens']+=call['reservation']['output_tokens']
        if row['details'].get('historical_unconverted_output_alias'):
            from experiments.budget.pricing import DeepSeekPrice,DEEPSEEK_TABLE
            price=DeepSeekPrice(DEEPSEEK_TABLE)
            for call in ledger['calls']:
                if call['usage'] is None:
                    # 历史原请求缺官方 max_tokens。默认非思考 8K 是新的安全上界，原预留不改写。
                    additional=price.amount(call['reservation']['input_tokens'],8192)-Decimal(call['reservation']['cost_usd'])
                    totals['historical_additional_cost_upper_bound_usd']+=max(Decimal(0),additional)
        row['files_count']=len(row.pop('files'));row.pop('details');report['runs'].append(row)
    for directory in directories:
        path=directory/'artifacts/recovery-owner.json'
        if not path.exists():continue
        journal=RecoveryJournal(json.loads(path.read_bytes())['journal'])
        if not journal.events_valid:raise RuntimeError('恢复 journal 链损坏')
        record=json.loads((journal.directory/'processes.json').read_bytes());signature=record.pop('hmac_sha256')
        expected=hmac.new(bytes.fromhex(journal.owner['nonce']),canonical_bytes(record),hashlib.sha256).hexdigest()
        if not hmac.compare_digest(signature,expected):raise RuntimeError('进程 HMAC 不匹配')
        identities=[journal.owner['owner_process']]+record['identities']+[r['payload']['identity'] for r in journal.events if r['kind'] in {'process_created','watchdog_started'}]
        report['live_recorded_processes'] += [r for r in identities if alive(r,boot_id=journal.owner['boot_id'])]
    client=docker.from_env(timeout=5)
    try:
        filters={'label':'cairn.experiment.component=c5-offline'}
        report['remaining']={k:[r.name for r in getattr(client,k).list(filters=filters,**({'all':True} if k=='containers' else {}))] for k in ('containers','volumes','networks')}
    finally:client.close()
    report['root_secret_hits']=sum(secret in p.read_bytes() for p in args.directory.rglob('*') if p.is_file())
    report['totals']={k:str(v) if isinstance(v,Decimal) else v for k,v in totals.items()}
    report['cost_upper_bound_usd']=str(totals['known_tariff_cost_usd']+totals['retained_cost_reservation_usd']+totals['historical_additional_cost_upper_bound_usd'])
    required={'admission-06','concurrent-03/run'}|{'faults-02/'+s for s in ('before-send','timeout','client-disconnect','worker-exit','lease-lost','cli-retry')}
    report['required_current_evidence']=sorted(required)
    current=[r for r in report['runs'] if Path(r['directory']).relative_to(args.directory).as_posix() in required]
    report['baseline_status']='PARTIAL; limited file runner accepted, global V0 observed equivalence/formal campaign profile not admitted'
    if (len(current)==len(required) and all(all(r['checks'].values()) for r in current) and not any(report['remaining'].values())
            and not report['live_recorded_processes'] and not report['root_secret_hits']):report['status']='PASSED'
    write_artifact_bytes(args.output,canonical_bytes(report))
    print(canonical_bytes({'status':report['status'],'runs':len(report['runs']),'totals':report['totals'],
                           'remaining':report['remaining'],'live_processes':len(report['live_recorded_processes']),
                           'secret_hits':report['root_secret_hits']}).decode())
    return 0 if report['status']=='PASSED' else 2


if __name__=='__main__':raise SystemExit(main())
