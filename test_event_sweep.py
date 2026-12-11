"""A closing or failing PR must not strand unrelated event-driven checks."""
import copy
import json
import os
import unittest
from unittest.mock import patch
import gate
import poll


class SweepTests(unittest.TestCase):
    def run_sweep(self, closed=False, retarget=False, fail_first=False, fail_auth=False):
        config = json.loads((gate.ROOT / 'deployment.json').read_text())
        repos = list(config['repositories'])

        def pr(repo, number):
            return {'number': number, 'state': 'open',
                    'base': {'sha': 'a' * 40, 'ref': 'main',
                             'repo': {'id': config['repositories'][repo]['repository_id'], 'full_name': repo}},
                    'head': {'sha': 'b' * 40}}

        def api(method, route, token):
            repo = next(r for r in repos if route.startswith('/repos/' + r + '/'))
            if '/pulls?' in route:
                return [pr(repo, 1), pr(repo, 2)]
            number = int(route.rsplit('/', 1)[1])
            result = pr(repo, number)
            if repo == repos[0] and number == 1:
                if closed:
                    result['state'] = 'closed'
                if retarget:
                    result['base']['ref'] = 'other'
            return result

        def check(config, repo, number, token, publish):
            if fail_first and repo == repos[0] and number == 1:
                raise ValueError('PR closed after second fetch')
            return {'conclusion': 'success'}

        def auth(config, entry):
            if fail_auth and entry == config['repositories'][repos[0]]:
                raise ValueError('Synthetic authentication failure')
            return 'synthetic-token'

        error = None
        with patch.dict(os.environ, {'GITHUB_REF': 'refs/heads/main', 'GITHUB_EVENT_NAME': 'workflow_dispatch'}, clear=True):
            with patch.object(gate, 'verify_runtime'), patch.object(poll, 'installation_token', side_effect=auth):
                with patch.object(gate, 'api', side_effect=api), patch.object(gate, 'run_gate', side_effect=check) as run:
                    try:
                        poll.main()
                    except ValueError as caught:
                        error = caught
        return repos, run.call_args_list, error

    def test_closed_pr_is_skipped_and_other_prs_run(self):
        repos, calls, error = self.run_sweep(closed=True)
        self.assertIsNone(error)
        self.assertEqual([(c.args[1], c.args[2]) for c in calls], [(repos[0], 2), (repos[1], 1), (repos[1], 2)])

    def test_retargeted_pr_is_skipped_and_other_prs_run(self):
        repos, calls, error = self.run_sweep(retarget=True)
        self.assertIsNone(error)
        self.assertEqual(len(calls), 3)

    def test_race_during_check_does_not_abort_other_prs(self):
        repos, calls, error = self.run_sweep(fail_first=True)
        self.assertIsNotNone(error)
        self.assertEqual(len(calls), 4)
        self.assertEqual(calls[-1].args[1:3], (repos[1], 2))

    def test_one_repository_auth_failure_does_not_abort_other_repository(self):
        repos, calls, error = self.run_sweep(fail_auth=True)
        self.assertIsNotNone(error)
        self.assertEqual([(c.args[1], c.args[2]) for c in calls], [(repos[1], 1), (repos[1], 2)])


if __name__ == '__main__':
    unittest.main()
