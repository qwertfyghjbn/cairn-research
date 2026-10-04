"""真实 API 请求的研究侧故障验收，Provider 故障仅用单独受控测试。"""
import argparse
from dataclasses import replace
import json
import os
from pathlib import Path
from experiments.config import canonical_bytes,resolve_spec
from experiments.deepseek_admission import credential
from experiments.protocol.io import write_artifact_bytes
from experiments.protocol.validate import validate_run
from experiments.runner import run


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--env-file',type=Path,required=True)
    parser.add_argument('--case',choices=['before-send','timeout','client-disconnect','worker-exit','lease-lost','cli-retry'])
    args=parser.parse_args();args.output.mkdir(parents=True,exist_ok=False)
    os.environ['EXPERIMENT_DEEPSEEK_API_KEY']=credential(args.env_file)
    reports=[]
    for fault in ([args.case] if args.case else ['before-send','timeout','client-disconnect','worker-exit','lease-lost','cli-retry']):
        directory=args.output/fault
        spec=resolve_spec('cairn-files-deepseek-v1','fixture:deepseek-file','deepseek-flash-c56-fault',1,'c56-fault',42)
        result=run(spec,directory,allow_real_provider=True,deepseek_fault=fault)
        directory=Path(result['directory'])
        validate_run(directory)
        egress=json.loads((directory/'artifacts/deepseek-egress.json').read_bytes())
        budget=json.loads((directory/'artifacts/budget-audit.json').read_bytes())['state']['ledger']
        audit=[json.loads(line) for line in (directory/'artifacts/proxy-audit.jsonl').read_bytes().splitlines()]
        rows=egress['records'];ledger=egress['ledger']
        checks={'run_v1':True,'owned_cleanup':result['cleanup_passed'],
                'attempt_cap':egress['attempted']<=2 and ledger['attempted']==egress['attempted'],
                'no_pending':not ledger['pending'] and not egress['pending'],
                'no_provider_fault_claim':True,'fault_observed':False}
        if fault=='before-send':
            checks['fault_observed']=egress['attempted']==0 and bool(rows) and all(r.get('rejected_before_send') and not r['transmission_started'] for r in rows)
        else:
            checks['fault_observed']=bool(rows) and all(r.get('provider_received') is True and r.get('provider_http_status')==200 and r['connection_closed'] for r in rows if r.get('budget_call_id'))
            checks['unknown_retains_reservation']=ledger['cost_usd'] is None and float(ledger['retained_cost_reservation_usd'])>0 and ledger['unknown_usage_calls']==egress['attempted']
        if fault=='cli-retry':
            checks['real_cli_retries']=egress['attempted']==2 and budget['attempted']==2 and any(r['kind']=='request_denied' and r.get('reason')=='llm_calls' for r in audit)
            checks['each_retry_shared_entry']=len([r for r in audit if r['kind']=='llm_call_started'])==2 and len({r.get('budget_call_id') for r in rows if r.get('request_sent')})==2
            commands=[json.loads(line) for line in (directory/'artifacts/runtime/driver-commands.jsonl').read_bytes().splitlines()]
            checks['single_actual_cli_invocation']=len(commands)==1
        if fault=='lease-lost':
            checks['lease_expiry_observed']=budget['closed_reason']=='supervisor_lease_lost' and all(r.get('lifecycle_evidence',{}).get('renewal_thread_stopped') for r in rows)
        if fault=='worker-exit':
            checks['actual_worker_exit']=all(r.get('lifecycle_evidence',{}).get('status_after_kill')=='exited' for r in rows)
        checks['fault_run_classified']=result['status']=='RUNTIME_INVALID'
        report={'case':fault,'status':'PASSED' if all(checks.values()) else 'PARTIAL','checks':checks,
                'evidence_type':'real_api_request_with_controlled_owned_lifecycle_injection',
                'provider_continued_generation':None,'invoice_cost_usd':None,'result':result,
                'egress_ledger':ledger,'gateway_ledger':budget,
                'note':'200 headers proves receipt; local close does not prove Provider generation stopped or no billing'}
        write_artifact_bytes(args.output/(fault+'-check.json'),canonical_bytes(report))
        reports.append(report)
        print(canonical_bytes({'case':fault,'status':report['status'],'checks':checks,'attempted':egress['attempted']}).decode(),flush=True)
        if report['status']!='PASSED':break
    final={'status':'PASSED' if all(r['status']=='PASSED' for r in reports) and (args.case or len(reports)==6) else 'PARTIAL',
           'cases':reports,'controlled_provider_statuses':'experiments.tests.test_deepseek 429/5xx/redirect; not real Provider faults',
           'total_attempt_cap':10 if args.case is None else 2,
           'attempted':sum(r['egress_ledger']['attempted'] for r in reports)}
    write_artifact_bytes(args.output/'report.json',canonical_bytes(final))
    return 0 if final['status']=='PASSED' else 2


if __name__=='__main__':raise SystemExit(main())
