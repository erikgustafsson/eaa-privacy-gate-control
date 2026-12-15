"""Exercise reviewed exceptions with synthetic data and local Git fixtures only."""
import copy
import hashlib
import json
import pathlib
import subprocess
import tempfile
import unittest

import scanner


# These impossible dates are synthetic reference numbers, not personal IDs.
REFERENCE = '20991399-9999'
OTHER_REFERENCE = '20991398-9998'
LINE = 'Synthetic reference: ' + REFERENCE
PATH = 'fixtures/reviewed.md'
ID_KIND = 'possible-personal-id'


def expected_fingerprint(category, path, line):
    # Do not use the implementation helper to generate the expected allowance.
    return hashlib.sha256('\0'.join((category, path, line)).encode('utf-8')).hexdigest()


def reviewed_exception(category=ID_KIND, path=PATH, line=LINE):
    return {
        'fingerprint': expected_fingerprint(category, path, line),
        'reason': 'Synthetic reference with an impossible calendar date.',
        'reviewed_by': 'synthetic-test-reviewer',
        'source': 'https://example.invalid/synthetic-review',
    }


class ExactExceptionTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix='eaa-exception-fixture-')
        self.addCleanup(self.directory.cleanup)
        self.repo = pathlib.Path(self.directory.name)
        self.git('init', '-q', '-b', 'main')
        self.git('config', 'user.name', 'Synthetic Maintainer')
        self.git('config', 'user.email', 'maintainer@example.invalid')
        (self.repo / 'README.md').write_text('Synthetic baseline.\n', encoding='utf-8')
        self.git('add', '.')
        self.git('commit', '-qm', 'Initial synthetic fixture')
        self.base = self.git('rev-parse', 'HEAD')
        self.policy = {
            'approved_findings': [],
            'require_retired_history_guard': True,
            'retired_commit_sha256': [hashlib.sha256(('0' * 40).encode()).hexdigest()],
        }

    def git(self, *args):
        return subprocess.check_output(
            ['git', '-C', str(self.repo), '-c', 'core.hooksPath=/dev/null',
             '-c', 'commit.gpgSign=false', *args],
            stderr=subprocess.DEVNULL,
        ).decode().strip()

    def commit_files(self, files, message='Add synthetic fixture'):
        for path, text in files.items():
            target = self.repo / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding='utf-8')
        self.git('add', '.')
        self.git('commit', '-qm', message)
        return self.git('rev-parse', 'HEAD')

    def scan(self, head, approvals=()):
        policy = copy.deepcopy(self.policy)
        policy['approved_findings'] = list(approvals)
        return scanner.scan(str(self.repo), self.base, head, policy)

    def assert_findings(self, result, expected):
        self.assertTrue(result['retired_history_guard_active'])
        self.assertCountEqual(
            [(finding['kind'], finding['fingerprint']) for finding in result['findings']],
            [(category, expected_fingerprint(category, path, line))
             for category, path, line in expected],
        )

    def test_exact_reviewed_line_is_allowed(self):
        head = self.commit_files({PATH: LINE + '\n'})
        self.assert_findings(self.scan(head), [(ID_KIND, PATH, LINE)])
        result = self.scan(head, [reviewed_exception()])
        self.assert_findings(result, [])
        self.assertEqual(result['commits_checked'], 1)

    def test_exception_is_bound_to_entire_line_including_whitespace(self):
        changed_lines = [LINE + '.', ' ' + LINE, LINE + ' ', 'Updated ' + LINE]
        head = self.commit_files({PATH: '\n'.join([LINE, *changed_lines]) + '\n'})
        result = self.scan(head, [reviewed_exception()])
        self.assert_findings(result, [(ID_KIND, PATH, line) for line in changed_lines])

    def test_exception_is_not_a_matched_substring_allowance(self):
        head = self.commit_files({PATH: LINE + '\n'})
        result = self.scan(head, [reviewed_exception(line=REFERENCE)])
        self.assert_findings(result, [(ID_KIND, PATH, LINE)])

    def test_same_line_in_different_path_is_flagged(self):
        other_path = 'fixtures/unreviewed.md'
        head = self.commit_files({PATH: LINE + '\n', other_path: LINE + '\n'})
        result = self.scan(head, [reviewed_exception()])
        self.assert_findings(result, [(ID_KIND, other_path, LINE)])

    def test_wrong_category_does_not_allow_the_line(self):
        head = self.commit_files({PATH: LINE + '\n'})
        result = self.scan(head, [reviewed_exception(category='phone-number')])
        self.assert_findings(result, [(ID_KIND, PATH, LINE)])

    def test_reviewing_one_category_leaves_other_category_flagged(self):
        line = LINE + '; contact: fixture@example.invalid'
        head = self.commit_files({PATH: line + '\n'})
        result = self.scan(head, [reviewed_exception(line=line)])
        self.assert_findings(result, [('email-address', PATH, line)])

    def test_added_personal_signal_invalidates_prior_line_review(self):
        line = LINE + '; contact: fixture@example.invalid'
        head = self.commit_files({PATH: line + '\n'})
        result = self.scan(head, [reviewed_exception()])
        self.assert_findings(result, [
            (ID_KIND, PATH, line), ('email-address', PATH, line),
        ])

    def test_unrelated_identifier_on_another_line_is_flagged(self):
        other_line = 'Unreviewed synthetic reference: ' + OTHER_REFERENCE
        head = self.commit_files({PATH: LINE + '\n' + other_line + '\n'})
        result = self.scan(head, [reviewed_exception()])
        self.assert_findings(result, [(ID_KIND, PATH, other_line)])

    def test_unrelated_identifier_added_to_reviewed_line_is_flagged(self):
        line = LINE + '; additional reference: ' + OTHER_REFERENCE
        head = self.commit_files({PATH: line + '\n'})
        result = self.scan(head, [reviewed_exception()])
        self.assert_findings(result, [(ID_KIND, PATH, line)])

    def test_file_exception_does_not_allow_commit_message(self):
        head = self.commit_files({PATH: LINE + '\n'}, message=LINE)
        result = self.scan(head, [reviewed_exception()])
        self.assert_findings(result, [(ID_KIND, '<commit-message>', LINE)])

    def test_line_number_is_not_part_of_the_exception(self):
        head = self.commit_files({PATH: 'A synthetic heading.\n\n' + LINE + '\n'})
        self.assert_findings(self.scan(head, [reviewed_exception()]), [])

    def test_transient_unreviewed_signal_is_not_hidden_by_reviewed_final_line(self):
        changed_line = LINE + '; contact: fixture@example.invalid'
        self.commit_files({PATH: changed_line + '\n'})
        head = self.commit_files({PATH: LINE + '\n'}, message='Remove synthetic contact')
        result = self.scan(head, [reviewed_exception()])
        self.assertEqual(result['commits_checked'], 2)
        self.assert_findings(result, [
            (ID_KIND, PATH, changed_line), ('email-address', PATH, changed_line),
        ])

    def test_incomplete_exception_metadata_is_rejected(self):
        head = self.commit_files({PATH: LINE + '\n'})
        for field in ('fingerprint', 'reason', 'reviewed_by', 'source'):
            for value in ('missing', '', None):
                with self.subTest(field=field, value=value):
                    exception = reviewed_exception()
                    if value == 'missing':
                        del exception[field]
                    else:
                        exception[field] = value
                    with self.assertRaisesRegex(ValueError, 'Incomplete reviewed exception'):
                        self.scan(head, [exception])

    def test_report_contains_no_source_text_or_file_path(self):
        line = LINE + '; contact: fixture@example.invalid'
        head = self.commit_files({PATH: line + '\n'})
        result = self.scan(head, [reviewed_exception()])
        self.assert_findings(result, [
            (ID_KIND, PATH, line), ('email-address', PATH, line),
        ])
        report = json.dumps(result)
        for private_value in (line, REFERENCE, 'fixture@example.invalid', PATH):
            self.assertNotIn(private_value, report)


if __name__ == '__main__':
    unittest.main()
