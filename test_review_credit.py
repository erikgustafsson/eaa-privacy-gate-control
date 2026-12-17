"""Synthetic review credits through the actual gate, without GitHub access."""
import copy
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import gate
import scanner


REPO = 'fixture/research'
ROUTE = '/repos/' + REPO
PR = ROUTE + '/pulls/126'
COMMENTS = PR + '/comments?per_page=100&page=1'
OPEN_PRS = ROUTE + '/pulls?state=open&base=main&per_page=100&page=1'
BASE, HEAD = 'a' * 40, 'b' * 40
MESSAGE = '<commit-message>'
SUBJECT = 'Apply suggestion from @reviewer'
EMAIL = 'reviewer@example.invalid'
NOREPLY = '222+reviewer@users.noreply.github.com'
TRAILER = 'Co-authored-by: Fixture Reviewer <' + EMAIL + '>'
BEFORE = '2026-01-01T10:00:00Z'
APPLIED = '2026-01-01T11:00:00Z'
AFTER = '2026-01-01T12:00:00Z'


def finding(text=TRAILER, line=3, sha=HEAD):
    return {'kind': 'email-address', 'commit': sha, 'origin': 'commit-message',
            'file_id': scanner.digest(MESSAGE)[:12], 'line': line,
            'fingerprint': scanner.fingerprint('email-address', MESSAGE, text)}


def actor(login, uid, name, email):
    return {'email': email, 'user': {'login': login, 'databaseId': uid, 'name': name}}


class ReviewCreditTests(unittest.TestCase):
    def setUp(self):
        self.config = json.loads((gate.ROOT / 'deployment.json').read_text())
        self.config.update(app_id=123, repositories={REPO: {'repository_id': 789}})
        self.credit_sha = HEAD
        self.repo = {'full_name': REPO, 'id': 789}
        self.pr = {'state': 'open', 'user': {'id': 111},
                   'base': {'sha': BASE, 'ref': 'main', 'repo': self.repo}, 'head': {'sha': HEAD}}
        self.main = {'sha': BASE}
        self.commit = {'message': SUBJECT + '\n\n' + TRAILER, 'committer': {'date': APPLIED},
                       'verification': {'verified': True, 'reason': 'valid'}}
        self.file = {'filename': 'doc.md', 'status': 'modified', 'additions': 1, 'deletions': 1,
                     'patch': '@@ -1,3 +1,3 @@\n Heading\n \n-Old wording\n+New wording'}
        self.rest = {'sha': HEAD, 'parents': [{'sha': BASE}], 'author': {'id': 111},
                     'committer': {'login': 'web-flow'}, 'commit': self.commit, 'files': [self.file]}
        self.author = actor('author', 111, 'Fixture Author', 'author@example.invalid')
        self.reviewer = actor('reviewer', 222, 'Fixture Reviewer', EMAIL)
        self.authors = {'totalCount': 2, 'nodes': [self.author, self.reviewer]}
        self.signature = {'isValid': True, 'state': 'VALID', 'wasSignedByGitHub': True}
        self.obj = {'oid': HEAD, 'signature': self.signature, 'authors': self.authors}
        self.repository = {'databaseId': 789, 'object': self.obj}
        self.node = {'id': 'comment-node', 'publishedAt': BEFORE, 'lastEditedAt': None, 'editor': None}
        self.graph = {'data': {'repository': self.repository, 'node': self.node}}
        self.comment = {
            'node_id': 'comment-node',
            'user': {'id': 222, 'login': 'reviewer', 'type': 'User'}, 'pull_request_review_id': 45,
            'path': 'doc.md', 'side': 'RIGHT', 'original_line': 3, 'original_start_line': None,
            'original_commit_id': BASE, 'body': '```suggestion\nNew wording\n```',
            'created_at': BEFORE, 'updated_at': BEFORE,
        }
        self.pages = {COMMENTS: [self.comment], OPEN_PRS: [{'number': 126, 'head': self.pr['head']}]}
        self.report = {'retired_history_guard_active': True, 'findings': [finding()]}
        self.outage = self.stale = None

    def api(self, method, path, token, body=None):
        self.calls.append((method, path))
        if self.outage == path:
            raise RuntimeError('private-api-error ' + EMAIL)
        if method == 'GET':
            if path == ROUTE:
                return self.repo
            if path == PR:
                pr = copy.deepcopy(self.pr)
                if self.stale and self.calls.count(('GET', PR)) > 1:
                    pr[self.stale]['sha'] = 'c' * 40
                return pr
            if path == ROUTE + '/git/ref/heads/main':
                return {'object': self.main}
            if path == ROUTE + '/commits/' + self.credit_sha:
                return copy.deepcopy(self.rest)
            if path in self.pages:
                return copy.deepcopy(self.pages[path])
        if method == 'POST' and path == '/graphql':
            self.query = body
            return copy.deepcopy(self.graph)
        if method == 'POST' and path == ROUTE + '/check-runs':
            self.publications.append(body)
            return {'app': {'id': 123}, 'head_sha': self.pr['head']['sha'], 'id': 42}
        if method == 'PATCH' and path == ROUTE + '/check-runs/42':
            self.publications.append(body)
            return {}
        self.unexpected.append((method, path))
        raise ValueError('Unexpected fixture request')

    def check(self, expected, scan=None):
        self.calls, self.unexpected, self.publications = [], [], []
        self.query = None
        result = gate.run_gate(self.config, REPO, 126, 'fixture-token', True, self.api,
                               scan or (lambda *args: copy.deepcopy(self.report)))
        self.assertEqual(self.unexpected, [])
        self.assertEqual(result['conclusion'], expected)
        self.assertEqual(len(self.publications), 2)
        self.assertEqual(self.publications[0]['head_sha'], self.pr['head']['sha'])
        self.assertEqual(self.publications[-1], result)
        published = json.dumps([self.publications, self.query])
        for value in (EMAIL, NOREPLY, 'example.invalid', 'Fixture Reviewer', 'doc.md',
                      'New wording', 'private-api-error', 'fixture-token'):
            self.assertNotIn(value, published)
        if expected == 'success':
            self.assertIn(('GET', ROUTE + '/commits/' + self.credit_sha), self.calls)
            self.assertEqual(self.query['variables'],
                             {'owner': 'fixture', 'name': 'research', 'oid': self.credit_sha,
                              'comment': 'comment-node'})
            evidence = self.calls.index(('GET', COMMENTS))
            self.assertIn(('GET', PR), self.calls[evidence + 1:])
        return result

    def reject_changes(self, *changes):
        for target, key, value in changes:
            with self.subTest(field=key, value=value), patch.dict(target, {key: value}):
                self.check('failure')

    def test_changed_verifier_pin_rejected_before_publication(self):
        self.config['runtime_sha256']['review_credit.py'] = '0' * 64
        with self.assertRaisesRegex(ValueError, 'Runtime integrity'):
            self.check('failure')
        self.assertEqual(self.calls, [])

    def test_signed_review_credit_matches_account_for_both_email_forms(self):
        for email in (EMAIL, NOREPLY):
            with self.subTest(email=email):
                trailer = TRAILER.replace(EMAIL, email)
                self.commit['message'] = SUBJECT + '\n\n' + trailer
                self.report['findings'] = [finding(trailer)]
                self.reviewer['email'] = email
                self.check('success')
                with patch.dict(self.reviewer['user'], databaseId=999):
                    self.check('failure')

    def test_noncanonical_or_additional_credit_never_approved(self):
        for message in (
            'Update doc.md\n\n' + TRAILER, SUBJECT.replace('reviewer', 'another') + '\n\n' + TRAILER,
            SUBJECT + '\n\n' + TRAILER.replace('Fixture Reviewer', 'Another Person'),
            SUBJECT + '\n\n' + TRAILER.replace(EMAIL, 'another@example.invalid'),
            SUBJECT + '\n\n' + TRAILER + ' <another@example.invalid>',
            SUBJECT + '\n\n' + TRAILER + '\n' + TRAILER,
            SUBJECT + '\n\n' + TRAILER + '\nUnrelated text',
            SUBJECT + '\n\n' + EMAIL,
        ):
            with self.subTest(message=message):
                self.commit['message'] = message
                self.report['findings'] = [finding(text, n) for n, text in
                                           enumerate(message.splitlines(), 1) if scanner.EMAIL.search(text)]
                self.check('failure')

    def test_finding_must_be_the_exact_scanned_trailer(self):
        item = self.report['findings'][0]
        self.reject_changes((item, 'line', 1), (item, 'file_id', '0' * 12),
                            (item, 'fingerprint', '0' * 64), (item, 'kind', 'phone-number'))
        del item['origin']
        self.check('failure')

    def test_signed_commit_and_repository_identity_required(self):
        verification = self.commit['verification']
        self.reject_changes(
            (self.repository, 'databaseId', 999), (self.obj, 'oid', 'c' * 40),
            (self.rest, 'sha', 'c' * 40), (self.rest['committer'], 'login', 'someone'),
            (verification, 'verified', False), (verification, 'reason', 'unsigned'),
            (self.signature, 'isValid', False), (self.signature, 'state', 'INVALID'),
            (self.signature, 'wasSignedByGitHub', False), (self.obj, 'signature', None),
            (self.rest, 'parents', []), (self.rest, 'parents', [{'sha': BASE}, {'sha': 'c' * 40}]))

    def test_actor_must_be_distinct_and_linked_to_same_reviewer(self):
        self.reject_changes(
            (self.rest['author'], 'id', 333), (self.reviewer, 'user', None),
            (self.reviewer, 'email', 'someone@example.invalid'),
            (self.reviewer['user'], 'name', 'Another Person'),
            (self.reviewer['user'], 'login', 'another'), (self.comment['user'], 'id', 333),
            (self.comment['user'], 'login', 'another'), (self.comment['user'], 'type', 'Bot'),
            (self.authors, 'totalCount', 3), (self.authors, 'nodes', [self.author]))
        self.rest['author']['id'] = 222
        self.authors['nodes'] = [self.reviewer, self.reviewer]
        self.check('failure')

    def test_self_review_or_unknown_pr_opener_cannot_approve_credit(self):
        self.pr['user']['id'] = 222  # Distinct from the commit author.
        self.check('failure')
        del self.pr['user']
        self.check('failure')

    def test_must_match_prior_review_on_same_parent_path_side_and_lines(self):
        self.reject_changes(
            (self.comment, 'original_commit_id', 'c' * 40), (self.comment, 'path', 'elsewhere.md'),
            (self.comment, 'side', 'LEFT'), (self.comment, 'original_line', 4),
            (self.comment, 'original_start_line', 2), (self.comment, 'pull_request_review_id', None),
            (self.comment, 'in_reply_to_id', 47),
            (self.comment, 'body', 'New wording'), (self.comment, 'body', '```suggestion\nDifferent\n```'),
            (self.comment, 'body', self.comment['body'] + '\n' + self.comment['body']),
            (self.comment, 'created_at', AFTER), (self.comment, 'updated_at', AFTER),
            (self.commit['committer'], 'date', 'invalid'))
        self.pages[COMMENTS] = []
        self.check('failure')

    def test_matching_multiline_suggestion_on_second_page(self):
        self.file.update(patch='@@ -2,2 +2,2 @@\n-Old\n-words\n+New\n+words',
                         deletions=2, additions=2)
        self.comment.update(original_start_line=2, start_side='RIGHT',
                            body='Suggestion\r\n```suggestion\r\nNew\r\nwords\r\n```')
        self.pages[COMMENTS] = [dict(self.comment, path='other.md')] * 100
        self.pages[COMMENTS.replace('&page=1', '&page=2')] = [self.comment]
        self.check('success')
        self.comment['start_side'] = 'LEFT'
        self.check('failure')

    def test_examples_edits_and_unpublished_comments_are_not_review_evidence(self):
        body = self.comment['body']
        self.reject_changes(
            (self.comment, 'body', '<!--\n' + body + '\n-->'),
            (self.comment, 'body', '````markdown\n' + body + '\n````'),
            (self.comment, 'body', '~~~\n' + body + '\n~~~'),
            (self.node, 'id', 'other'), (self.node, 'publishedAt', AFTER),
            (self.node, 'publishedAt', None), (self.node, 'lastEditedAt', BEFORE),
            (self.node, 'editor', {'login': 'other'}))

    def test_single_complete_replacement_required(self):
        diff = self.file['patch']
        self.reject_changes(
            (self.rest, 'files', [self.file, dict(self.file, filename='extra.md')]),
            (self.file, 'status', 'added'), (self.file, 'patch', None),
            (self.file, 'patch', diff + ' altered'), (self.file, 'additions', 2),
            (self.file, 'deletions', 2))
        self.file.update(patch=diff + '\n@@ -12 +12 @@\n-A\n+B', additions=2, deletions=2)
        self.check('failure')

    def test_review_credit_does_not_clear_file_content_or_history_findings(self):
        for item in ({'kind': 'email-address', 'file_id': scanner.digest('doc.md')[:12],
                      'line': 3, 'commit': HEAD, 'fingerprint': scanner.fingerprint('email-address', 'doc.md', TRAILER)},
                     {'kind': 'retired-history', 'location': 'PR ancestry'}):
            with self.subTest(kind=item['kind']):
                self.report['findings'] = [finding(), item]
                result = self.check('failure')
                self.assertIn(item['kind'], result['output']['summary'])

    def test_other_signal_on_the_same_trailer_survives(self):
        name = 'Fixture Reviewer +00000000000'
        trailer = TRAILER.replace('Fixture Reviewer', name)
        self.reviewer['user']['name'] = name
        self.commit['message'] = SUBJECT + '\n\n' + trailer
        self.assertEqual(scanner.signals(trailer), ['email-address', 'phone-number'])
        phone = dict(finding(trailer), kind='phone-number',
                     fingerprint=scanner.fingerprint('phone-number', MESSAGE, trailer))
        del phone['origin']
        self.report['findings'] = [finding(trailer), phone]
        result = self.check('failure')
        self.assertIn('phone-number: 1', result['output']['summary'])
        self.assertNotIn('+00000000000', json.dumps(result))

    def test_api_errors_including_partial_graphql_result_fail_closed(self):
        for path in (ROUTE + '/commits/' + HEAD, '/graphql', COMMENTS, OPEN_PRS):
            with self.subTest(path=path):
                self.outage = path
                self.check('failure')
                self.assertIn(path, [p for _, p in self.calls])
        self.outage = None
        self.graph['errors'] = [{'message': 'private-api-error ' + EMAIL}]
        self.check('failure')

    def test_missing_history_guard_cannot_be_overridden_by_credit(self):
        self.report['retired_history_guard_active'] = False
        self.check('failure')
        self.assertNotIn(('GET', ROUTE + '/commits/' + HEAD), self.calls)

    def test_credit_cannot_transfer_to_another_pr_with_the_same_head(self):
        other = {'number': 127, 'head': {'sha': 'c' * 40}}
        self.pages[OPEN_PRS].append(other)
        self.check('success')
        other['head']['sha'] = HEAD
        self.check('failure')
        self.pages[OPEN_PRS] = [other]
        self.check('failure')

    def test_credit_cannot_bypass_stale_checks(self):
        for self.stale in ('head', 'base', None):
            with self.subTest(stale=self.stale):
                if self.stale is None:
                    self.main['sha'] = 'c' * 40
                result = self.check('failure')
                self.assertIn('changed', result['output']['summary'])

    def local_history(self, path, replacement, later_edit=False):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        env = {'PATH': os.environ['PATH'], 'HOME': temp.name, 'GIT_CONFIG_NOSYSTEM': '1',
               'GIT_AUTHOR_DATE': APPLIED, 'GIT_COMMITTER_DATE': APPLIED}

        def git(*args):
            return subprocess.check_output(
                ['git', '-c', 'user.name=Fixture Author', '-c', 'user.email=author@example.invalid', *args],
                cwd=temp.name, env=env, stderr=subprocess.DEVNULL).decode().strip()

        def commit(line, message):
            (Path(temp.name) / path).write_text('Heading\n\n' + line + '\n', encoding='utf-8')
            git('add', '--', path)
            git('commit', '-qm', message)
            return git('rev-parse', 'HEAD')

        git('init', '-q', '--template=', '-b', 'main')
        base = commit('Old wording', 'Baseline')
        self.credit_sha = credit = commit(replacement, self.commit['message'])
        head = commit('Later wording', 'Later edit') if later_edit else credit
        self.main['sha'] = self.pr['base']['sha'] = base
        self.pr['head']['sha'] = head
        self.rest.update(sha=credit, parents=[{'sha': base}])
        self.obj['oid'] = credit
        self.file.update(filename=path, patch=self.file['patch'].replace('New wording', replacement))
        self.comment.update(path=path, original_commit_id=base,
                            body='```suggestion\n' + replacement + '\n```')

        def scan(config, repo, number, base_sha, head_sha):
            self.scanned = scanner.scan(temp.name, base_sha, head_sha, {
                'approved_findings': [], 'require_retired_history_guard': True,
                'retired_commit_sha256': ['0' * 64]})
            return copy.deepcopy(self.scanned)
        return scan

    def test_earlier_credit_uses_original_commit_after_later_edit(self):
        scan = self.local_history('doc.md', 'New wording', later_edit=True)
        self.check('success', scan)
        self.assertEqual(self.scanned['commits_checked'], 2)
        self.assertEqual(self.scanned['findings'], [finding(sha=self.rest['sha'])])

    def test_literal_message_filename_identical_line_and_hash_stays_blocked(self):
        scan = self.local_history(MESSAGE, TRAILER)
        self.check('failure', scan)
        message = finding(sha=self.rest['sha'])
        file_item = message.copy()
        del file_item['origin']
        self.assertCountEqual(self.scanned['findings'], [message, file_item])


if __name__ == '__main__':
    unittest.main()
