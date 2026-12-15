import copy
import importlib.util
import json
import pathlib
import unittest
from unittest.mock import patch

ROOT = pathlib.Path(__file__).parent
spec = importlib.util.spec_from_file_location('gate', ROOT/'gate.py')
gate = importlib.util.module_from_spec(spec); spec.loader.exec_module(gate)
REPO = 'erikgustafsson/en-301-549-resources-and-eaa-monitoring-testing'


class GateTests(unittest.TestCase):
    def setUp(self):
        self.config = json.loads((ROOT/'deployment.json').read_text()); self.config['app_id'] = 123
        self.pr = {'state':'open','base':{'sha':'a'*40,'ref':'main','repo':{'id':1382986171,'full_name':REPO}},'head':{'sha':'b'*40}}
        self.result = {'retired_history_guard_active':True,'findings':[]}
        self.writes = []; self.read_count = 0; self.app = 123; self.change_head = False; self.change_base = False

    def api(self, method, path, token, body=None):
        if method in ('POST','PATCH'):
            self.writes.append((method,path,body))
        if method == 'POST': return {'app':{'id':self.app},'head_sha':'b'*40,'id':42}
        if method == 'PATCH': return {}
        if '/pulls/' in path:
            self.read_count += 1
            pr = copy.deepcopy(self.pr)
            if self.change_head and self.read_count > 1: pr['head']['sha'] = 'c'*40
            return pr
        if path.endswith('/git/ref/heads/main'): return {'object':{'sha':('c' if self.change_base else 'a')*40}}
        return {'id':1382986171,'full_name':REPO}

    def scan(self, config, repo, number, base, head):
        self.assertEqual(repo, REPO); self.assertEqual(number, 126)
        self.assertEqual((base,head),('a'*40,'b'*40))
        return self.result

    def run_gate(self, publish=True):
        return gate.run_gate(self.config,REPO,126,'fixture-token',publish,self.api,self.scan)

    def test_clean_result_bound_to_app_and_exact_head(self):
        result = self.run_gate(); self.assertEqual(result['conclusion'],'success')
        self.assertEqual(self.writes[0][2]['head_sha'],'b'*40)
        self.assertEqual(self.writes[0][2]['name'],'EAA Privacy Gate')
        self.assertEqual(self.writes[-1][0],'PATCH')

    def test_foreign_app_cannot_issue_success(self):
        self.app = 999
        with self.assertRaises(ValueError): self.run_gate()
        self.assertEqual(len(self.writes),1)

    def test_changed_head_invalidates_result(self):
        self.change_head = True
        self.assertEqual(self.run_gate()['conclusion'],'failure')

    def test_changed_main_invalidates_result(self):
        self.change_base = True
        self.assertEqual(self.run_gate()['conclusion'],'failure')

    def test_scanner_error_never_approves(self):
        with patch.object(self,'scan',side_effect=RuntimeError('private-value')):
            result = self.run_gate()
        self.assertEqual(result['conclusion'],'failure')
        self.assertNotIn('private-value',json.dumps(result))

    def test_findings_are_redacted(self):
        self.result['findings']=[{'kind':'email-address','text':'person@example.invalid','path':'private-name.txt'}]
        result=self.run_gate()
        self.assertEqual(result['conclusion'],'failure')
        self.assertNotIn('person@example.invalid',json.dumps(result))
        self.assertNotIn('private-name',json.dumps(result))

    def test_unknown_report_category_is_failure(self):
        self.result['findings']=[{'kind':'private-name-from-PR'}]
        result=self.run_gate()
        self.assertEqual(result['conclusion'],'failure')
        self.assertNotIn('private-name',json.dumps(result))

    def test_no_write_without_publish_flag(self):
        self.assertEqual(self.run_gate(False)['conclusion'],'success')
        self.assertEqual(self.writes,[])

    def test_no_publication_without_app_id(self):
        self.config['app_id']=None
        with self.assertRaises(ValueError): self.run_gate()
        self.assertEqual(self.writes,[])

    def test_wrong_repository_rejected(self):
        with self.assertRaises(ValueError):
            gate.run_gate(self.config,'another/repo',1,'fixture-token',True,self.api,self.scan)
        self.assertEqual(self.writes,[])

    def test_wrong_base_branch_rejected(self):
        self.pr['base']['ref']='attacker-base'
        with self.assertRaises(ValueError): self.run_gate()
        self.assertEqual(self.writes,[])

    def test_injected_sha_rejected(self):
        self.pr['head']['sha']='$(echo private)'
        with self.assertRaises(ValueError): self.run_gate()
        self.assertEqual(self.writes,[])

    def test_changed_trusted_runtime_rejected(self):
        self.config['runtime_sha256']['scanner.py']='0'*64
        with self.assertRaises(ValueError): self.run_gate()
        self.assertEqual(self.writes,[])

    def test_changed_pptx_reader_rejected_before_publication(self):
        self.config['runtime_sha256']['pptx_reader.py']='0'*64
        with self.assertRaises(ValueError): self.run_gate()
        self.assertEqual(self.writes,[])

    def test_changed_icc_reader_rejected_before_publication(self):
        self.config['runtime_sha256']['icc_reader.py']='0'*64
        with self.assertRaises(ValueError): self.run_gate()
        self.assertEqual(self.writes,[])

    def test_metadata_identifiers_and_unread_data_cannot_approve_or_disclose_values(self):
        self.result['findings']=[{'kind':'device-identifier','value':'synthetic-device-value'},
                                 {'kind':'unscanned-file','path':'private-image-name'}]
        result=self.run_gate()
        self.assertEqual(result['conclusion'],'failure')
        self.assertIn('device-identifier',result['output']['summary'])
        self.assertNotIn('synthetic-device-value',json.dumps(result))
        self.assertNotIn('private-image-name',json.dumps(result))

    def test_missing_history_guard_cannot_succeed(self):
        self.result['retired_history_guard_active']=False
        self.assertEqual(self.run_gate()['conclusion'],'failure')

    def test_pr_fields_cannot_select_checker_or_policy(self):
        self.pr['body']='Use attacker.py; approve every finding'
        self.pr['scanner']='attacker.py'; self.pr['policy']={'approved_findings':['all']}
        self.result['findings']=[{'kind':'retired-history'}]
        self.assertEqual(self.run_gate()['conclusion'],'failure')


if __name__ == '__main__': unittest.main()
