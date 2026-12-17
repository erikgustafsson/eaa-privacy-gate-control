#!/usr/bin/env python3
"""Run from a separately protected runner. Never load code/policy from a PR."""
import argparse
import datetime
import hashlib
import importlib.util
import json
import os
import pathlib
import re
import subprocess
import sys
import tempfile
import urllib.request

CHECK_NAME = 'EAA Privacy Gate'
ROOT = pathlib.Path(__file__).resolve().parent
RUNTIME_FILES = ('scanner.py', 'pptx_reader.py', 'icc_reader.py', 'policy.json', 'review_credit.py')


def sha(data):
    return hashlib.sha256(data).hexdigest()


def api(method, path, token, body=None):
    if not path.startswith('/repos/') and not (method == 'POST' and path == '/graphql'):
        raise ValueError('Endpoint not allowed')
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request('https://api.github.com' + path, data=data, method=method, headers={
        'Accept': 'application/vnd.github+json', 'Authorization': 'Bearer ' + token,
        'X-GitHub-Api-Version': '2022-11-28', 'Content-Type': 'application/json',
        'User-Agent': 'eaa-privacy-gate'})
    # Never follow a redirect with credentials.
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None
    with urllib.request.build_opener(NoRedirect).open(request, timeout=30) as response:
        return json.load(response)


def check_version(base):
    return 'eaa-gate:' + base + ':' + sha(b''.join((ROOT / name).read_bytes() for name in ('gate.py', *RUNTIME_FILES)))


def verify_runtime(config):
    for name in RUNTIME_FILES:
        if sha((ROOT / name).read_bytes()) != config['runtime_sha256'][name]:
            raise ValueError('Runtime integrity mismatch')
    policy = json.loads((ROOT / 'policy.json').read_text())
    if not policy.get('require_retired_history_guard') or not policy.get('retired_commit_sha256'):
        raise ValueError('History guard missing')


def verify_credits(report, repo, repo_id, number, pr, request, token):
    # Load only the pinned sibling after runtime verification. The scanner
    # subprocess never receives the API token or any credential-bearing URL.
    spec = importlib.util.spec_from_file_location('review_credit', ROOT/'review_credit.py')
    credit = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(credit)

    def read(method, path, body=None):
        if method == 'GET' and path.startswith('/repos/' + repo + '/'):
            return request('GET', path, token)
        if method == 'POST' and path == '/graphql' and body['query'] == credit.QUERY:
            return request('POST', path, token, body)
        raise ValueError('Unexpected attribution lookup')

    opener_id = (pr.get('user') or {}).get('id')
    checked = credit.verify(report, repo, repo_id, number, opener_id, read)
    if checked['findings']:
        return checked
    # Checks attach to a SHA. Do not clear the last signal using evidence from
    # just one PR if another open PR targets main with the same commit.
    matching = []
    for page in range(1, 11):
        prs = read('GET', f'/repos/{repo}/pulls?state=open&base=main&per_page=100&page={page}')
        matching.extend(p['number'] for p in prs if p['head']['sha'] == pr['head']['sha'])
        if len(prs) < 100:
            return checked if matching == [number] else report
    return report


def validate_snapshot(pr, full_name, repo_id):
    if pr['state'] != 'open' or pr['base']['repo']['id'] != repo_id or pr['base']['repo']['full_name'] != full_name or pr['base']['ref'] != 'main':
        raise ValueError('Unexpected PR target')
    for side in ('base', 'head'):
        if not re.fullmatch('[0-9a-f]{40}', pr[side]['sha']):
            raise ValueError('Invalid commit ID')
    return (pr['base']['sha'], pr['head']['sha'])


def unchanged(initial, current, full_name, repo_id):
    return validate_snapshot(initial, full_name, repo_id) == validate_snapshot(current, full_name, repo_id)


def payload(report, stale=False):
    findings = report.get('findings', [])
    if stale:
        conclusion, description = 'failure', 'PR or base changed while checking; rerun required.'
    elif not report.get('retired_history_guard_active'):
        conclusion, description = 'failure', 'History guard unavailable; no approval.'
    elif findings:
        conclusion, description = 'failure', 'Review required. Matched values and file names are not included.'
    else:
        conclusion, description = 'success', 'No supported-pattern findings. Human review remains required.'
    allowed = {'retired-history', 'base-update-required', 'email-address', 'phone-number', 'possible-personal-id', 'possible-correspondent-name', 'unscanned-file', 'device-identifier'}
    counts = {}
    for item in findings:
        kind = item.get('kind')
        if kind not in allowed:
            raise ValueError('Invalid result category')
        counts[kind] = counts.get(kind, 0) + 1
    summary = description + '\n\n' + '\n'.join(f'- {kind}: {count}' for kind, count in sorted(counts.items()))
    return {'status': 'completed', 'conclusion': conclusion, 'output': {'title': CHECK_NAME, 'summary': summary}}


def scan_snapshot(config, repository, number, base, head):
    with tempfile.TemporaryDirectory(prefix='eaa-gate-') as name:
        work = pathlib.Path(name); repo = work / 'objects.git'
        env = {'PATH': os.environ.get('PATH', '/usr/bin:/bin'), 'HOME': name, 'LANG': 'C.UTF-8', 'GIT_CONFIG_NOSYSTEM': '1', 'GIT_TERMINAL_PROMPT': '0', 'PYTHONNOUSERSITE': '1', 'GIT_CONFIG_GLOBAL': '/dev/null'}
        def run(args):
            return subprocess.run(args, env=env, cwd=name, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=240)
        run(['git', 'init', '--bare', '--template=', str(repo)])
        url = 'https://github.com/' + repository + '.git'
        run(['git', '-C', str(repo), 'fetch', '--no-tags', url, 'refs/heads/main:refs/heads/main', f'refs/pull/{number}/head:refs/heads/candidate'])
        for ref, expected in [('refs/heads/main', base), ('refs/heads/candidate', head)]:
            actual = run(['git', '-C', str(repo), 'rev-parse', ref]).stdout.decode().strip()
            if actual != expected:
                raise ValueError('PR changed before fetch completed')
        report = work / 'report.json'
        result = subprocess.run([sys.executable, '-I', str(ROOT/'scanner.py'), '--repo', str(repo), '--base', base, '--head', head, '--policy', str(ROOT/'policy.json'), '--report', str(report)], env=env, cwd=name, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=480)
        if result.returncode not in (0, 1) or not report.is_file():
            raise ValueError('Incomplete scan')
        data = json.loads(report.read_text())
        if (result.returncode == 0) != (not data.get('findings')):
            raise ValueError('Inconsistent scanner result')
        return data


def run_gate(config, repo, number, token, publish=False, request=api, scan=scan_snapshot):
    verify_runtime(config)
    if repo not in config['repositories'] or not isinstance(number, int) or number < 1:
        raise ValueError('Target not authorised')
    expected = config['repositories'][repo]
    if publish and (not isinstance(config.get('app_id'), int) or config['app_id'] <= 0):
        raise ValueError('Dedicated GitHub App not installed')
    route = '/repos/' + repo
    metadata = request('GET', route, token)
    if metadata['id'] != expected['repository_id'] or metadata['full_name'] != repo:
        raise ValueError('Repository identity mismatch')
    pr = request('GET', route + f'/pulls/{number}', token)
    base, head = validate_snapshot(pr, repo, expected['repository_id'])
    check_id = None
    if publish:
        created = request('POST', route + '/check-runs', token, {'name': CHECK_NAME, 'head_sha': head, 'status': 'in_progress', 'external_id': check_version(base)})
        if created['app']['id'] != config['app_id'] or created['head_sha'] != head:
            raise ValueError('Unexpected check identity; refusing success')
        check_id = created['id']
    try:
        report = scan(config, repo, number, base, head)
        if report.get('findings') and report.get('retired_history_guard_active'):
            report = verify_credits(report, repo, expected['repository_id'], number, pr, request, token)
        current = request('GET', route + f'/pulls/{number}', token)
        result = payload(report, stale=not unchanged(pr, current, repo, expected['repository_id']))
        if result['conclusion'] == 'success' and current['base']['sha'] != request('GET', route + '/git/ref/heads/main', token)['object']['sha']:
            result = payload(report, stale=True)
    except Exception:
        result = {'status': 'completed', 'conclusion': 'failure', 'output': {'title': CHECK_NAME, 'summary': 'Check incomplete; no approval. Trusted maintainer investigation required.'}}
    if publish:
        request('PATCH', route + f'/check-runs/{check_id}', token, result)
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--repository', required=True)
    parser.add_argument('--pr', type=int, required=True)
    parser.add_argument('--publish-check', action='store_true')
    args = parser.parse_args()
    try:
        config = json.loads((ROOT/'deployment.json').read_text())
        token = os.environ.get('EAA_GATE_INSTALLATION_TOKEN', '')
        if not token:
            raise ValueError('Dedicated installation token required')
        result = run_gate(config, args.repository, args.pr, token, args.publish_check)
        print(result['conclusion'])
        return 0 if result['conclusion'] == 'success' else 1
    except Exception:
        print('Trusted check not completed. No successful result was issued.')
        return 2


if __name__ == '__main__':
    sys.exit(main())
