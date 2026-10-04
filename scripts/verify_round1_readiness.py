"""正式第一轮的只读门禁；复核新准入、当前观测对照和既有机制证据。"""
import argparse
from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import hmac
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'scripts'))
from experiments.config import CONFIG_ROOT, canonical_bytes, profile
from experiments.deepseek_admission import credential
from experiments.model_proxy.deepseek_contract import require_admission, require_observed, software_identity, contract_identity
from experiments.protocol.io import write_artifact_bytes
from experiments.protocol.validate import validate_run
from verify_c56_acceptance import inspect


def main():
    import docker
    from experiments.c54_observed import compare
    from experiments.runtime.recovery import RecoveryJournal, alive
    from experiments.budget.pricing import price_for
    from experiments.round1 import spec_for
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--env-file', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        raise FileExistsError('复核报告不能覆盖')
    before = software_identity()
    cfg = profile('campaigns', 'round1-files-v1', CONFIG_ROOT)
    secret = credential(args.env_file).encode()
    report = {'status': 'BLOCKED', 'software_sha256': before, 'contract_sha256': contract_identity(True),
              'admission': require_admission(True), 'observed': require_observed(), 'checks': {},
              'scope': 'READY_FOR_ROUND1_FILES；当前受限文件 runner 和预算校准，非全局 V0/服务题/完整 benchmark 准入',
              'real_provider_requests': 0, 'historical_evidence': [], 'live_processes': []}
    checks = report['checks']
    observed = ROOT / cfg['observed_evidence']['path']
    directories = []
    for workers in (1, 2):
        reference, sidecar = [observed.parent / f'w{workers}-{mode}' for mode in ('reference', 'observed')]
        for directory in (reference, sidecar):
            validate_run(directory)
            directories.append(directory)
        result = compare(reference, sidecar, workers)
        checks[f'observed_w{workers}'] = result['passed']
    historical = ROOT / 'smoke-results/20261003-runner-c56'
    for suffix in ('admission-06', 'concurrent-03/run', *('faults-02/' + name for name in
                   ('before-send', 'timeout', 'client-disconnect', 'worker-exit', 'lease-lost', 'cli-retry'))):
        directory = historical / suffix
        row = inspect(directory, secret)
        report['historical_evidence'].append({'path': directory.relative_to(ROOT).as_posix(), 'checks': row['checks']})
        checks['historical_' + suffix] = all(row['checks'].values())
        directories.append(directory)
    new_admission = ROOT / report['admission']['path']
    admitted = json.loads(new_admission.read_bytes())
    ledger = admitted['ledger']
    checks['exactly_four_real_requests'] = ledger['attempted'] == 4 and len(admitted['requests']) == 4
    checks['admission_usage_known'] = ledger['unknown_usage_calls'] == 0 and not ledger['pending']
    checks['admission_profiles'] = admitted['admitted_profiles']['budget'] == profile('budgets', cfg['budget'], CONFIG_ROOT)
    report['admission_usage'] = {key: ledger[key] for key in ('attempted', 'input_tokens', 'output_tokens',
        'cost_usd', 'known_cost_usd', 'retained_cost_reservation_usd', 'invoice_cost_usd')}
    checks['admission_cost_ceiling'] = Decimal(ledger['accounted_cost_usd']) <= Decimal('1.27')
    previews = [spec_for(w, s) for w in cfg['workers'] for s in cfg['seeds']]
    checks['six_frozen_conditions'] = len(previews) == 6 and all(s.task_hash == cfg['task_hash'] for s in previews)
    report['task_hash'] = previews[0].task_hash
    now = datetime.now(timezone.utc)
    table = previews[0].model['metering']['resolved_price_table']
    checks['price_current'] = price_for(table).valid_at(now.isoformat())
    checks['complete_run_fits_price_validity'] = (datetime.fromisoformat(table['expires_utc']) - now).total_seconds() > 1920
    report['price_expires_utc'] = table['expires_utc']
    directories.append(new_admission.parent)
    for directory in directories:
        path = directory / 'artifacts/recovery-owner.json'
        if not path.exists():
            continue
        journal = RecoveryJournal(json.loads(path.read_bytes())['journal'])
        record = json.loads((journal.directory / 'processes.json').read_bytes())
        signature = record.pop('hmac_sha256')
        expected = hmac.new(bytes.fromhex(journal.owner['nonce']), canonical_bytes(record), hashlib.sha256).hexdigest()
        if not journal.events_valid or not hmac.compare_digest(signature, expected):
            raise ValueError('历史/当前恢复所有权证据无效')
        identities = [journal.owner['owner_process']] + record['identities'] + [r['payload']['identity']
            for r in journal.events if r['kind'] in {'process_created', 'watchdog_started'}]
        report['live_processes'] += [r for r in identities if alive(r, boot_id=journal.owner['boot_id'])]
    client = docker.from_env(timeout=5)
    try:
        filters = {'label': 'cairn.experiment.component=c5-offline'}
        report['remaining'] = {kind: [r.name for r in getattr(client, kind).list(filters=filters,
            **({'all': True} if kind == 'containers' else {}))] for kind in ('containers', 'volumes', 'networks')}
    finally:
        client.close()
    checks['no_resources'] = not any(report['remaining'].values())
    checks['no_live_processes'] = not report['live_processes']
    report['secret_hits'] = sum(secret in p.read_bytes() for p in new_admission.parent.parent.rglob('*') if p.is_file())
    checks['secret_scan'] = report['secret_hits'] == 0
    checks['software_frozen'] = before == software_identity()
    if all(checks.values()):
        report['status'] = 'READY_FOR_ROUND1_FILES'
    write_artifact_bytes(args.output, canonical_bytes(report))
    print(canonical_bytes({k: report[k] for k in ('status', 'checks', 'admission_usage', 'remaining')}).decode())
    return 0 if all(checks.values()) else 2


if __name__ == '__main__':
    raise SystemExit(main())
