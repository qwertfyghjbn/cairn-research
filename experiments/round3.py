"""冻结第三轮边界批次入口；默认预览，显式 --execute 才运行一个条件。"""
import argparse
import json
import os

from experiments.config import CONFIG_ROOT, ROOT, canonical_bytes, profile, resolve_spec
from experiments.model_proxy.deepseek_contract import require_admission


def spec_for(task, workers, seed):
    cfg = profile('campaigns', 'round3-boundary-v1', CONFIG_ROOT)
    if task not in cfg['tasks']:
        raise ValueError(f'任务不在 round3-boundary-v1 冻结清单内：{task}')
    return resolve_spec(cfg['system'], task, cfg['model'], workers, cfg['budget'], seed)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--task', required=True)
    parser.add_argument('--workers', type=int, required=True)
    parser.add_argument('--seed', type=int, required=True)
    parser.add_argument('--execute', action='store_true')
    parser.add_argument('--env-file', type=__import__('pathlib').Path)
    args = parser.parse_args()
    spec = spec_for(args.task, args.workers, args.seed)
    admission = require_admission(campaign='round3')
    short = args.task.split(':', 1)[1].lower()
    target = ROOT / 'runs/round3-boundary-v1' / f'{short}-w{args.workers}-s{args.seed}'
    if target.exists():
        raise FileExistsError('该冻结条件已有运行目录，不覆盖、不续写、不自动补跑')
    if not args.execute:
        print(canonical_bytes({'mode': 'dry-run', 'spec': spec.to_dict(), 'task_hash': spec.task_hash,
                              'admission': admission, 'output': target.as_posix()}).decode())
        return 0
    from experiments.deepseek_admission import credential
    from experiments.runner import run
    key = credential(args.env_file)
    if not key:
        raise ValueError('缺少研究侧 API 凭据')
    os.environ['EXPERIMENT_DEEPSEEK_API_KEY'] = key
    value = run(spec, target, allow_real_provider=True)
    print(json.dumps(value, ensure_ascii=False))
    return 0 if value['protocol_valid'] and value['status'] != 'RUNTIME_INVALID' else 2


if __name__ == '__main__':
    raise SystemExit(main())
