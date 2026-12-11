import json
import os
import unittest
from unittest.mock import patch
import event
import gate


class EventContextTests(unittest.TestCase):
    def setUp(self):
        self.config = json.loads((gate.ROOT / 'deployment.json').read_text())
        self.repo = next(iter(self.config['repositories']))
        self.env = {'GITHUB_REPOSITORY': self.repo,
                    'GITHUB_REPOSITORY_ID': str(self.config['repositories'][self.repo]['repository_id']),
                    'GITHUB_REF': 'refs/heads/main',
                    'GITHUB_WORKFLOW_REF': self.repo + '/.github/workflows/eaa-privacy-check.yml@refs/heads/main',
                    'GITHUB_EVENT_NAME': 'workflow_run', 'EAA_CONTROLLER_SHA': 'a' * 40}

    def test_only_main_trusted_workflow_and_configured_repository_allowed(self):
        for update in [{'GITHUB_REPOSITORY': 'attacker/fork'},
                       {'GITHUB_REPOSITORY_ID': '1'},
                       {'GITHUB_REF': 'refs/pull/42/merge'},
                       {'GITHUB_REF': 'refs/tags/main'},
                       {'GITHUB_WORKFLOW_REF': self.repo + '/.github/workflows/evil.yml@refs/heads/main'},
                       {'GITHUB_EVENT_NAME': 'pull_request'},
                       {'GITHUB_EVENT_NAME': 'pull_request_target'},
                       {'EAA_CONTROLLER_SHA': 'main'}]:
            with self.subTest(update=update):
                with self.assertRaises(ValueError):
                    event.validate_context(self.config, dict(self.env, **update))

    def test_invalid_context_fails_before_git_or_credentials(self):
        with patch.dict(os.environ, dict(self.env, GITHUB_REF='refs/heads/attacker'), clear=True):
            with patch.object(event.subprocess, 'run') as git, patch.object(event.poll, 'sweep') as sweep:
                with self.assertRaises(ValueError):
                    event.main()
                git.assert_not_called()
                sweep.assert_not_called()

    def test_wrong_checkout_fails_before_credentials(self):
        with patch.dict(os.environ, self.env, clear=True):
            with patch.object(event.subprocess, 'run') as git, patch.object(event.poll, 'sweep') as sweep:
                git.return_value.stdout = b'bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb\n'
                with self.assertRaises(ValueError):
                    event.main()
                sweep.assert_not_called()

    def test_checks_only_current_repository_and_ignores_event_target_injection(self):
        for event_name in ('workflow_run', 'push', 'workflow_dispatch'):
            with patch.dict(os.environ, dict(self.env, GITHUB_EVENT_NAME=event_name,
                                           INPUT_REPOSITORY='attacker/fork', INPUT_REF='attacker'), clear=True):
                with patch.object(event.subprocess, 'run') as git, patch.object(event.poll, 'sweep') as sweep:
                    git.return_value.stdout = b'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\n'
                    event.main()
                    sweep.assert_called_once_with(self.config, [self.repo], force=True)


if __name__ == '__main__':
    unittest.main()
