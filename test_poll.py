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

class KeyTests(unittest.TestCase):
    def test_fixed_codes_without_secret_content(self):
        cases = [('', 'key_missing'), ('not a PEM', 'key_pem_delimiters_invalid'),
                 (r'header\nbody', 'key_contains_literal_backslash_n'),
                 ('-----BEGIN ENCRYPTED PRIVATE KEY-----\nsecret', 'key_is_encrypted'),
                 ('-----BEGIN RSA PRIVATE KEY-----\nProc-Type: 4,ENCRYPTED\nsecret', 'key_is_encrypted')]
        for value, code in cases:
            with self.subTest(code=code), patch.dict('os.environ', {'EAA_GATE_PRIVATE_KEY': value}):
                with self.assertRaises(poll.KeyConfigurationError) as caught: poll.signing_key()
                self.assertEqual(str(caught.exception), code)

    def test_generated_pem_signs_without_contacting_github(self):
        import subprocess
        key = subprocess.run(['openssl', 'genrsa', '2048'], capture_output=True, check=True).stdout.decode()
        class Response:
            def __enter__(self): return self
            def __exit__(self, *args): pass
            def read(self): return b'{"token":"synthetic-token"}'
        with patch.dict('os.environ', {'EAA_GATE_PRIVATE_KEY': key}), patch.object(poll.urllib.request, 'build_opener') as opener:
            opener.return_value.open.return_value = Response()
            self.assertEqual(poll.installation_token({'app_id': 123}, {'installation_id': 123, 'repository_id': 1}), 'synthetic-token')
            request = opener.return_value.open.call_args.args[0]
            self.assertTrue(request.get_header('Authorization').startswith('Bearer '))

    def test_invalid_key_body_reports_only_fixed_code(self):
        with patch.dict('os.environ', {'EAA_GATE_PRIVATE_KEY': '-----BEGIN PRIVATE KEY-----\nsynthetic-invalid-data\n-----END PRIVATE KEY-----'}):
            with self.assertRaises(poll.KeyConfigurationError) as caught:
                poll.installation_token({'app_id':123}, {'installation_id':123, 'repository_id':1})
            self.assertEqual(str(caught.exception), 'key_rejected_by_openssl')

if __name__=='__main__':unittest.main()
