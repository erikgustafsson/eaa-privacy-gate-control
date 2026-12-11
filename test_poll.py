import copy
import importlib.util
import pathlib
import sys
import unittest
from unittest.mock import patch

ROOT=pathlib.Path(__file__).parent
sys.path.insert(0,str(ROOT))
import gate
import poll

class PollTests(unittest.TestCase):
    def setUp(self):
        self.pr={'base':{'sha':'a'*40},'head':{'sha':'b'*40}}
        self.run={'app':{'id':123},'name':gate.CHECK_NAME,'external_id':gate.check_version('a'*40),'status':'completed','conclusion':'success'}

    def checked(self,run):
        with patch.object(gate,'api',return_value={'check_runs':[run]}):
            return poll.already_checked('owner/repo',self.pr,'fixture',123)

    def test_same_name_wrong_app_does_not_skip(self):
        self.run['app']['id']=999;self.assertFalse(self.checked(self.run))

    def test_old_base_does_not_skip(self):
        self.run['external_id']=gate.check_version('c'*40);self.assertFalse(self.checked(self.run))

    def test_old_runtime_does_not_skip(self):
        self.run['external_id']='outdated';self.assertFalse(self.checked(self.run))

    def test_skipped_or_neutral_is_not_approval(self):
        for conclusion in ['skipped','neutral','cancelled','timed_out',None]:
            self.run['conclusion']=conclusion;self.assertFalse(self.checked(self.run))

    def test_incomplete_check_does_not_skip(self):
        self.run['status']='in_progress';self.assertFalse(self.checked(self.run))

    def test_current_dedicated_app_result_can_be_reused(self):
        self.assertTrue(self.checked(self.run))

    def test_untrusted_event_ref_rejected_before_credentials(self):
        for ref,event in [('refs/pull/1/merge','pull_request'),('refs/heads/attacker','workflow_dispatch'),('refs/heads/main','pull_request_target')]:
            with patch.dict('os.environ',{'GITHUB_REF':ref,'GITHUB_EVENT_NAME':event},clear=True):
                with self.assertRaises(ValueError): poll.main()

    def test_missing_installation_is_not_usable(self):
        with self.assertRaises(ValueError):
            poll.installation_token({'app_id':123},{'repository_id':1})

if __name__=='__main__':unittest.main()
