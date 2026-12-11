#!/usr/bin/env python3
"""Trusted control repository only. No PR workflow invokes this runner."""
import base64
import json
import os
import pathlib
import subprocess
import tempfile
import time
import urllib.request
import gate


def encoded(data):
    return base64.urlsafe_b64encode(data).rstrip(b'=')


class KeyConfigurationError(ValueError):
    """Contains only fixed diagnostic codes, never credential text."""


def signing_key():
    value = os.environ.get('EAA_GATE_PRIVATE_KEY', '')
    if not value.strip():
        raise KeyConfigurationError('key_missing')
    if r'\n' in value:
        raise KeyConfigurationError('key_contains_literal_backslash_n')
    lines = value.strip().splitlines()
    if lines[0] == '-----BEGIN ENCRYPTED PRIVATE KEY-----' or any(line.startswith('Proc-Type: 4,ENCRYPTED') for line in lines):
        raise KeyConfigurationError('key_is_encrypted')
    endings = {'-----BEGIN RSA PRIVATE KEY-----': '-----END RSA PRIVATE KEY-----',
               '-----BEGIN PRIVATE KEY-----': '-----END PRIVATE KEY-----'}
    if lines[0] not in endings or lines[-1] != endings[lines[0]]:
        raise KeyConfigurationError('key_pem_delimiters_invalid')
    return value


def installation_token(config, entry):
    if not isinstance(config.get('app_id'), int) or config['app_id'] <= 0:
        raise ValueError('App ID not configured')
    if not isinstance(entry.get('installation_id'), int) or entry['installation_id'] <= 0:
        raise ValueError('Installation not configured')
    now = int(time.time())
    message = encoded(b'{"alg":"RS256","typ":"JWT"}') + b'.' + encoded(json.dumps({'iat':now-60,'exp':now+540,'iss':str(config['app_id'])}).encode())
    with tempfile.TemporaryDirectory(prefix='eaa-gate-key-') as name:
        key = pathlib.Path(name)/'key.pem'
        key.write_text(signing_key()); key.chmod(0o600)
        try:
            signature = subprocess.run(['openssl','dgst','-sha256','-sign',str(key)],input=message,stdout=subprocess.PIPE,stderr=subprocess.PIPE,check=True,timeout=10).stdout
        except subprocess.CalledProcessError:
            raise KeyConfigurationError('key_rejected_by_openssl') from None
    jwt = (message + b'.' + encoded(signature)).decode()
    body = json.dumps({'repository_ids':[entry['repository_id']], 'permissions':{'contents':'read','pull_requests':'read','checks':'write'}}).encode()
    url = f'https://api.github.com/app/installations/{entry["installation_id"]}/access_tokens'
    request = urllib.request.Request(url,data=body,headers={'Accept':'application/vnd.github+json','Authorization':'Bearer '+jwt,'X-GitHub-Api-Version':'2022-11-28','Content-Type':'application/json','User-Agent':'eaa-privacy-gate'},method='POST')
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self,*args,**kwargs): return None
    with urllib.request.build_opener(NoRedirect).open(request,timeout=30) as response:
        result=json.load(response)
    return result['token']


def already_checked(repo, pr, token, app_id):
    route = f'/repos/{repo}/commits/{pr["head"]["sha"]}/check-runs?check_name=EAA%20Privacy%20Gate&filter=latest&per_page=100'
    runs = gate.api('GET',route,token)['check_runs']
    version = gate.check_version(pr['base']['sha'])
    return any(r['app']['id']==app_id and r['name']==gate.CHECK_NAME and r.get('external_id')==version and r['status']=='completed' and r.get('conclusion') in ('success','failure') for r in runs)


def main():
    # These are defence in depth. The external environment must also allow only main.
    if os.environ.get('GITHUB_REF') != 'refs/heads/main' or os.environ.get('GITHUB_EVENT_NAME') not in ('schedule','workflow_dispatch'):
        raise ValueError('Untrusted execution context')
    config=json.loads((gate.ROOT/'deployment.json').read_text()); gate.verify_runtime(config)
    print('Runtime integrity verified')
    sweep(config, list(config['repositories']), force=os.environ.get('GITHUB_EVENT_NAME') == 'workflow_dispatch')


def sweep(config, repositories, force=False):
    completed = 0
    incomplete = 0
    for repo in repositories:
        entry = config['repositories'][repo]
        try:
            print('Authenticating configured installation: ' + repo)
            token = installation_token(config, entry)
            print('Installation authenticated')
            for page in range(1, 11):
                prs = gate.api('GET', f'/repos/{repo}/pulls?state=open&base=main&per_page=100&page={page}', token)
                for listed in prs:
                    try:
                        number = listed['number']
                        if type(number) is not int or number < 1:
                            raise ValueError('Invalid PR number')
                        # Re-fetch: a PR may close or change base after listing.
                        pr = gate.api('GET', f'/repos/{repo}/pulls/{number}', token)
                        target = pr['base']['repo']
                        if target['id'] != entry['repository_id'] or target['full_name'] != repo:
                            raise ValueError('Repository identity mismatch')
                        if pr['state'] != 'open' or pr['base']['ref'] != 'main':
                            continue
                        gate.validate_snapshot(pr, repo, entry['repository_id'])
                        if force or not already_checked(repo, pr, token, config['app_id']):
                            gate.run_gate(config, repo, number, token, publish=True)
                            completed += 1
                    except Exception:
                        # Do not let a race or failed PR prevent unrelated checks.
                        incomplete += 1
                        print('One PR could not be checked; continuing. No implicit approval.')
                if len(prs) < 100:
                    break
            else:
                raise ValueError('Pagination limit: incomplete polling')
        except Exception:
            incomplete += 1
            print('One repository sweep incomplete; continuing. No implicit approval.')
    print(f'Trusted checks completed: {completed}; incomplete operations: {incomplete}')
    if incomplete:
        raise ValueError('Incomplete sweep; recovery run required')


if __name__=='__main__':
    try: main()
    except Exception as error:
        print('Trusted polling incomplete. No implicit approval; inspect privately.')
        print('Failure category: ' + type(error).__name__)
        if isinstance(error, KeyConfigurationError):
            print('Credential configuration: ' + str(error))
        if isinstance(error, urllib.error.HTTPError):
            print('HTTP status: ' + str(error.code))
        raise SystemExit(2)
