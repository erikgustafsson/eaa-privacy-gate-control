#!/usr/bin/env python3
"""Conservative review signals; never print matched text or execute PR code."""
import argparse
import difflib
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys

EMAIL = re.compile(r"[\w.!#$%&'*+/=?^`{|}~-]+@[\w.-]+\.[A-Za-z]{2,}")
PHONE = re.compile(r'(?<!\w)\+\d[\d ()-]{7,}\d(?!\w)')
ID = re.compile(r'(?<!\d)(?:19|20)?\d{6}[-+]\d{4}(?!\d)')
WORD = r"[A-ZÀ-ÖØ-Þ][a-zà-öø-ÿ]+(?:[-’'][A-ZÀ-ÖØ-Þ]?[a-zà-öø-ÿ]+)*"
NAME = re.compile(r'(?i:reply from|response from|signed by|contact person|named contact|svar från|kontaktperson|undertecknat av|best regards|kind regards)\s*[:,]?\s*(' + WORD + r'(?:\s+' + WORD + r'){1,4})')
# Only capitalisation in the candidate, not in the lead-in, is significant.
CANDIDATE = re.compile(WORD + r'(?:\s+' + WORD + r'){1,4}')
RULES = [('email-address', EMAIL), ('phone-number', PHONE), ('possible-personal-id', ID)]
MAX_BYTES = 2_000_000

# Resolve only the adjacent, pinned controller module, including under Python -I.
# Never import a helper from the candidate repository or current working directory.
_pptx_spec = importlib.util.spec_from_file_location('trusted_pptx_reader', Path(__file__).with_name('pptx_reader.py'))
_pptx = importlib.util.module_from_spec(_pptx_spec)
_pptx_spec.loader.exec_module(_pptx)


def digest(value):
    return hashlib.sha256(value.encode('utf-8')).hexdigest()


def git(repo, *args):
    return subprocess.check_output(['git', '-C', repo, '--no-pager', '--literal-pathspecs', *args], stderr=subprocess.DEVNULL, timeout=60)


def fingerprint(category, path, text):
    return digest(category + '\0' + path + '\0' + text)


def signals(text):
    found = {kind for kind, pattern in RULES if pattern.search(text)}
    if any(CANDIDATE.fullmatch(m.group(1)) for m in NAME.finditer(text)):
        found.add('possible-correspondent-name')
    return sorted(found)


def blob(repo, commit, path):
    if not commit:
        return b''
    entry = git(repo, 'ls-tree', '-z', commit, '--', path)
    if not entry:
        return b''
    metadata = entry.split(b'\t', 1)[0].split()
    if len(metadata) != 3 or metadata[1] != b'blob':
        return None
    oid = metadata[2].decode('ascii')
    size = int(git(repo, 'cat-file', '-s', oid))
    if size > MAX_BYTES:
        return None
    data = git(repo, 'cat-file', 'blob', oid)
    if data.startswith(b'version https://git-lfs.github.com/spec/v1'):
        return None
    return data



def scan(repo, base, head, policy):
    for value in (base, head):
        if not re.fullmatch(r'[0-9a-f]{40}', value):
            raise ValueError('Expected full commit IDs')
    if git(repo, 'rev-parse', '--is-shallow-repository').strip() != b'false':
        raise ValueError('Full history is required')
    git(repo, 'cat-file', '-e', base + '^{commit}')
    git(repo, 'cat-file', '-e', head + '^{commit}')
    allowed = set()
    for item in policy['approved_findings']:
        if not all(item.get(k) for k in ('fingerprint', 'reason', 'reviewed_by', 'source')):
            raise ValueError('Incomplete reviewed exception')
        allowed.add(item['fingerprint'])
    findings = []
    retired = set(policy['retired_commit_sha256'])
    if policy.get('require_retired_history_guard') and not retired:
        raise ValueError('Retired history guard is required')
    if any(not isinstance(value, str) or not re.fullmatch(r'[0-9a-f]{64}', value) for value in retired):
        raise ValueError('Invalid retired-commit fingerprint')
    ancestry = git(repo, 'rev-list', head).decode().splitlines()
    if any(digest(commit) in retired for commit in ancestry):
        findings.append({'kind': 'retired-history', 'location': 'PR ancestry'})
        return {'commits_checked': 0, 'retired_history_guard_active': True, 'content_scan_skipped': 'retired-history', 'findings': findings}
    try:
        git(repo, 'merge-base', '--is-ancestor', base, head)
    except subprocess.CalledProcessError:
        findings.append({'kind': 'base-update-required', 'location': 'PR ancestry'})
    commits = git(repo, 'rev-list', '--reverse', head, '--not', base).decode().splitlines()
    if len(commits) > 2000:
        raise ValueError('Commit limit exceeded; manual complete review required')
    def inspect(text, path, commit, line, *, message=False):
        for kind in signals(text):
            key = fingerprint(kind, path, text)
            if key not in allowed:
                finding = {'kind': kind, 'commit': commit, 'file_id': digest(path)[:12], 'line': line, 'fingerprint': key}
                # The literal filename <commit-message> is also legal in Git.
                # Only this call site can attest the origin of a message finding.
                if message and kind == 'email-address':
                    finding['origin'] = 'commit-message'
                findings.append(finding)
    for commit in commits:
        message = git(repo, 'show', '-s', '--format=%B', commit).decode('utf-8', 'replace')
        for n, line in enumerate(message.splitlines(), 1):
            inspect(line, '<commit-message>', commit, n, message=True)
        parents = git(repo, 'show', '-s', '--format=%P', commit).decode().split()
        parent = parents[0] if parents else None
        args = ['diff-tree', '--root', '--no-commit-id', '--name-only', '-r', '-z', '--no-renames']
        paths = git(repo, *args, *([parent] if parent else []), commit).split(b'\0')
        for raw in filter(None, paths):
            path = raw.decode('utf-8', 'surrogateescape')
            new, old = blob(repo, commit, path), blob(repo, parent, path)
            if new == b'':
                continue
            if path.lower().endswith('.pptx'):
                try:
                    if new is None:
                        raise _pptx.IncompletePptx('resource-limit')
                    inspection = _pptx.inspect_pptx(new)
                    for part, text in inspection['segments']:
                        for n, line in enumerate(text.splitlines(), 1):
                            before = len(findings)
                            inspect(line, path + '::pptx/' + part, commit, n)
                            # Publish only hashed positions, never ZIP names or text.
                            for finding in findings[before:]:
                                finding['file_id'] = digest(path)[:12]
                                finding['part_id'] = digest(part)[:12]
                    for part, value in inspection['identifiers']:
                        key = fingerprint('device-identifier', path + '::pptx/' + part, value)
                        if key not in allowed:
                            findings.append({'kind': 'device-identifier', 'commit': commit,
                                             'file_id': digest(path)[:12],
                                             'part_id': digest(part)[:12], 'fingerprint': key})
                    for part, code in inspection['unread']:
                        if code not in _pptx._CODES:
                            raise _pptx.IncompletePptx('unreadable-package')
                        findings.append({'kind': 'unscanned-file', 'commit': commit,
                                         'file_id': digest(path)[:12],
                                         'part_id': digest(part)[:12], 'reason': code})
                except _pptx.IncompletePptx as error:
                    findings.append({'kind': 'unscanned-file', 'commit': commit,
                                     'file_id': digest(path)[:12], 'reason': error.code})
                continue
            try:
                if new is None or old is None or b'\0' in new or b'\0' in old:
                    raise UnicodeError()
                before, after = old.decode('utf-8').splitlines(), new.decode('utf-8').splitlines()
            except UnicodeError:
                findings.append({'kind': 'unscanned-file', 'commit': commit, 'file_id': digest(path)[:12]})
                continue
            for operation, _, _, j1, j2 in difflib.SequenceMatcher(None, before, after, autojunk=False).get_opcodes():
                if operation in ('insert', 'replace'):
                    for n in range(j1, j2):
                        inspect(after[n], path, commit, n + 1)
    return {'commits_checked': len(commits), 'retired_history_guard_active': bool(retired), 'findings': findings}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--repo', default='.')
    parser.add_argument('--base', required=True)
    parser.add_argument('--head', required=True)
    parser.add_argument('--policy', required=True)
    parser.add_argument('--report', required=True)
    args = parser.parse_args()
    try:
        with open(args.policy, encoding='utf-8') as handle:
            policy = json.load(handle)
        result = scan(args.repo, args.base, args.head, policy)
        with open(args.report, 'w', encoding='utf-8') as handle:
            json.dump(result, handle, indent=2)
        count = len(result['findings'])
        lines = ['## Personal data review', '', f'{result["commits_checked"]} new commits inspected; {count} review signals.', '', 'Matched text, names, email addresses and file names are not printed.', 'File IDs are SHA-256(path), first 12 characters; locate files locally in the indicated commit.', 'These are review signals, not proof of personal data or a complete privacy audit.']
        if result.get('content_scan_skipped'):
            lines += ['', 'Content scanning stopped because this PR contains retired history. Rebuild the change on clean history first.']
        if not result['retired_history_guard_active']:
            lines += ['', '**Historical commit blocklist is not configured.**']
        for f in result['findings'][:100]:
            lines.append('- ' + f['kind'] + ': ' + (f.get('commit', '')[:12] + ' file ' + f.get('file_id', '-') + ' line ' + str(f.get('line', '-')) if 'commit' in f else f['location']))
        if count > 100:
            lines.append('More than 100 findings: detailed manual review required; no clean result.')
        summary = '\n'.join(lines) + '\n'
        print(summary)
        if os.environ.get('GITHUB_STEP_SUMMARY'):
            with open(os.environ['GITHUB_STEP_SUMMARY'], 'a', encoding='utf-8') as handle:
                handle.write(summary)
        return 1 if count else 0
    except (ValueError, KeyError, UnicodeError, OSError, subprocess.SubprocessError):
        print('Personal data review incomplete. Check inputs/history and run a complete review; no clean result.')
        return 2


if __name__ == '__main__':
    sys.exit(main())
