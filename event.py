#!/usr/bin/env python3
"""Run pinned controller code from a protected monitored-repository main job."""
import json
import os
import re
import subprocess
import gate
import poll


def validate_context(config, env):
    repo = env.get('GITHUB_REPOSITORY', '')
    if repo not in config['repositories']:
        raise ValueError('Repository not configured')
    if env.get('GITHUB_REPOSITORY_ID') != str(config['repositories'][repo]['repository_id']):
        raise ValueError('Repository identity mismatch')
    if (env.get('GITHUB_REF') != 'refs/heads/main' or
            env.get('GITHUB_WORKFLOW_REF') != repo + '/.github/workflows/eaa-privacy-check.yml@refs/heads/main' or
            env.get('GITHUB_EVENT_NAME') not in ('workflow_run', 'push', 'workflow_dispatch')):
        raise ValueError('Untrusted execution context')
    if not re.fullmatch('[0-9a-f]{40}', env.get('EAA_CONTROLLER_SHA', '')):
        raise ValueError('Controller must be pinned')
    return repo


def main():
    config = json.loads((gate.ROOT / 'deployment.json').read_text())
    repo = validate_context(config, os.environ)
    actual = subprocess.run(['git', '-C', str(gate.ROOT), 'rev-parse', 'HEAD'],
                            capture_output=True, check=True, timeout=10).stdout.decode().strip()
    if actual != os.environ['EAA_CONTROLLER_SHA']:
        raise ValueError('Unexpected controller version')
    gate.verify_runtime(config)
    # Read PRs afresh from this repository only. Never accept event-provided refs,
    # installations, reports, commands or credentials as scan instructions.
    poll.sweep(config, [repo], force=True)


if __name__ == '__main__':
    try:
        main()
    except Exception:
        print('Trusted App check incomplete. No implicit approval; inspect privately.')
        raise SystemExit(2)
