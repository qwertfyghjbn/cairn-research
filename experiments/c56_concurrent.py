"""真实双 Worker 人工文件验收；会话和工具时间证据不以 HTTP 重叠代替。"""
import argparse
from datetime import datetime
import json
import os
import re
import hashlib
from pathlib import Path
from experiments.config import canonical_bytes, resolve_spec
from experiments.deepseek_admission import credential
from experiments.protocol.io import write_artifact_bytes
from experiments.protocol.validate import validate_run
from experiments.runner import run


def evidence(directory):
    sessions=[]; executions=[]
    for path in sorted((directory/'artifacts/sessions').rglob('*.jsonl')):
        rows=[json.loads(r) for r in path.read_bytes().splitlines()]
        calls={}
        for row in rows:
            message=row.get('message',{})
            if message.get('role')=='assistant':
                for item in message.get('content',[]):
                    if item.get('type')=='toolCall':calls[item['id']]=item
            if message.get('role')=='toolResult':
                call=calls.get(message.get('toolCallId'),{})
                texts='\n'.join(i.get('text','') for i in message.get('content',[]))
                # 原始 helper JSON 在实际 bash 结果内；不能从模型描述推定工具执行。
                for line in texts.splitlines():
                    try:value=json.loads(line)
                    except ValueError:continue
                    if (isinstance(value,dict) and value.get('lane') in ('A','B')
                            and call.get('name')=='bash'
                            and re.search(r'python3\s+/home/kali/workspace/pyinstxtractor\.py\s+'+value['lane']+r'\b', str(call.get('arguments',{})))
                            and value.get('sha256')==hashlib.sha256(('synthetic-'+value['lane']).encode()).hexdigest()
                            and type(value.get('start_ns')) is int and type(value.get('end_ns')) is int
                            and value['end_ns']-value['start_ns']>=12_000_000_000):
                        executions.append({'worker':path.relative_to(directory/'artifacts/sessions').parts[0],
                            'session':path.relative_to(directory).as_posix(),'tool_call':call,
                            'tool_result':message,'interval':value})
        if any(r.get('message',{}).get('role')=='toolResult' for r in rows):
            sessions.append({'worker':path.relative_to(directory/'artifacts/sessions').parts[0],
                'path':path.relative_to(directory).as_posix(),
                'start':datetime.fromisoformat(rows[0]['timestamp']).timestamp(),
                'end':max(datetime.fromisoformat(r['timestamp']).timestamp() for r in rows)})
    seen=set();unique=[]
    for value in executions:
        key=(value['worker'],value['interval']['lane'],value['interval']['start_ns'],value['interval']['end_ns'])
        if key not in seen:
            seen.add(key);unique.append(value)
    executions=unique
    overlaps=[{'a':a,'b':b,'overlap_ns':min(a['interval']['end_ns'],b['interval']['end_ns'])-max(a['interval']['start_ns'],b['interval']['start_ns'])}
        for i,a in enumerate(executions) for b in executions[i+1:] if a['worker']!=b['worker']
        and a['interval']['lane']!=b['interval']['lane']
        and min(a['interval']['end_ns'],b['interval']['end_ns'])>max(a['interval']['start_ns'],b['interval']['start_ns'])]
    active_overlap=[{'a':a,'b':b,'seconds':min(a['end'],b['end'])-max(a['start'],b['start'])}
        for i,a in enumerate(sessions) for b in sessions[i+1:] if a['worker']!=b['worker'] and min(a['end'],b['end'])>max(a['start'],b['start'])]
    return {'evidence_type':'real_provider_and_actual_pi_local_tools','executions':executions,
        'tool_overlaps':overlaps,'tool_session_activity':sessions,'session_overlaps':active_overlap,
        'passed':bool(overlaps)}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--env-file',type=Path,required=True)
    args=parser.parse_args();args.output.mkdir(parents=True,exist_ok=False)
    os.environ['EXPERIMENT_DEEPSEEK_API_KEY']=credential(args.env_file)
    spec=resolve_spec('cairn-files-deepseek-v1','fixture:deepseek-concurrent','deepseek-flash-c56',2,'c56-concurrent',42)
    result=run(spec,args.output/'run',allow_real_provider=True)
    directory=Path(result['directory'])
    validate_run(directory)
    observed=evidence(directory)
    checks={'run_v1':True,'runtime_valid':result['status']!='RUNTIME_INVALID',
            'cleanup':result['cleanup_passed'],'actual_overlap':observed['passed']}
    report={'status':'PASSED' if all(checks.values()) else 'PARTIAL','checks':checks,'concurrency':observed,
            'controlled_races':'experiments.tests.test_deepseek_budget（另行受控测试，非真实并发）','result':result}
    write_artifact_bytes(args.output/'report.json',canonical_bytes(report))
    print(canonical_bytes({'status':report['status'],'checks':checks,'tool_overlaps':len(observed['tool_overlaps'])}).decode())
    return 0 if report['status']=='PASSED' else 2


if __name__=='__main__':raise SystemExit(main())
