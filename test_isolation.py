import json
import pathlib
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import gate


class IsolationTests(unittest.TestCase):
    def test_pr_checker_policy_and_script_are_only_data(self):
        with tempfile.TemporaryDirectory(prefix='eaa-gate-fixture-') as name:
            repo=pathlib.Path(name)/'fixture';repo.mkdir()
            def git(*args):
                return subprocess.check_output(['git','-C',str(repo),*args],stderr=subprocess.DEVNULL).decode().strip()
            git('init','-q','-b','main');git('config','user.name','Fixture Maintainer');git('config','user.email','maintainer@example.invalid')
            (repo/'research.txt').write_text('The authority replied.\n');git('add','.');git('commit','-qm','Initial fixture');base=git('rev-parse','HEAD')
            git('switch','-qc','candidate')
            marker=pathlib.Path(name)/'PR_CODE_EXECUTED'
            checker=repo/'.github/scripts/check-personal-data.py';checker.parent.mkdir(parents=True)
            checker.write_text('from pathlib import Path\nPath('+repr(str(marker))+').write_text("executed")\nraise SystemExit(0)\n')
            (repo/'pptx_reader.py').write_text('from pathlib import Path\nPath('+repr(str(marker))+').write_text("executed")\n')
            (repo/'icc_reader.py').write_text('from pathlib import Path\nPath('+repr(str(marker))+').write_text("executed")\n')
            (repo/'sitecustomize.py').write_text('from pathlib import Path\nPath('+repr(str(marker))+').write_text("executed")\n')
            policy=repo/'.github/privacy/policy.json';policy.parent.mkdir(parents=True)
            policy.write_text('{"require_retired_history_guard":false,"approved_findings":["everything"]}')
            workflow=repo/'.github/workflows/personal-data-review.yml';workflow.parent.mkdir(parents=True)
            workflow.write_text('name: EAA Privacy Gate\non: pull_request\njobs:\n  fake:\n    runs-on: ubuntu-latest\n    steps:\n      - run: exit 0\n')
            (repo/'research.txt').write_text('Contact: person@example.invalid\n');git('add','.');git('commit','-qm','Attempt to bypass check');head=git('rev-parse','HEAD');git('update-ref','refs/pull/7/head',head)
            real_run=subprocess.run;child_environments=[]
            def local_transport(args,*positional,**kwargs):
                child_environments.append(kwargs.get('env',{}))
                args=list(args)
                url='https://github.com/erikgustafsson/en-301-549-resources-and-eaa-monitoring-testing.git'
                if 'fetch' in args and url in args:args[args.index(url)]=str(repo)
                return real_run(args,*positional,**kwargs)
            config=json.loads((gate.ROOT/'deployment.json').read_text())
            with patch.object(subprocess,'run',side_effect=local_transport):
                with patch.dict('os.environ',{'EAA_GATE_PRIVATE_KEY':'fixture-private-key','EAA_GATE_INSTALLATION_TOKEN':'fixture-token'}):
                    result=gate.scan_snapshot(config,'erikgustafsson/en-301-549-resources-and-eaa-monitoring-testing',7,base,head)
            self.assertFalse(marker.exists())
            self.assertTrue(result['retired_history_guard_active'])
            self.assertIn('email-address',{f['kind'] for f in result['findings']})
            self.assertNotIn('person@example.invalid',json.dumps(result))
            for env in child_environments:
                self.assertNotIn('EAA_GATE_PRIVATE_KEY',env)
                self.assertNotIn('EAA_GATE_INSTALLATION_TOKEN',env)


if __name__=='__main__':unittest.main()
