"""Verify one GitHub suggestion credit without trusting a PR-controlled trailer."""
import datetime
import hashlib
import re


# Only repository and GitHub object identifiers go into this read query.
# GitActor.user resolves the address to an account even when the profile hides it.
QUERY = """
query SuggestionCredit($owner: String!, $name: String!, $oid: GitObjectID!, $comment: ID!) {
  node(id: $comment) {
    ... on PullRequestReviewComment { id publishedAt lastEditedAt editor { login } }
  }
  repository(owner: $owner, name: $name) {
    databaseId
    object(oid: $oid) {
      ... on Commit {
        oid
        signature { isValid state wasSignedByGitHub }
        authors(first: 3) {
          totalCount
          nodes { email user { databaseId login name } }
        }
      }
    }
  }
}
"""
CREDIT = re.compile(
    r'Apply suggestion from @(?P<login>[A-Za-z0-9][A-Za-z0-9-]{0,38})\n\n'
    r'Co-authored-by: (?P<name>[^<>\x00-\x1f@\x7f]{1,160}) '
    r'<(?P<email>[^<>\s@]{1,128}@[^<>\s@]{1,253})>\n?'
)
MESSAGE_ID = hashlib.sha256(b'<commit-message>').hexdigest()[:12]
MAX_CREDITS = 10
MAX_PAGES = 3


def _replacement(file):
    """Return one complete contiguous replacement and its original line range."""
    if file.get('status') != 'modified':
        return None
    lines = file.get('patch', '').split('\n')
    header = re.match(r'^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@', lines[0])
    if not header:
        return None
    old, old_count, new, new_count = (int(n or 1) for n in header.groups())
    if old != new or old < 1:
        return None
    tags = ''.join(line[:1] for line in lines[1:])
    if not re.fullmatch(r' *-+\++ *', tags) or len(tags) != len(lines) - 1:
        return None
    deleted, added, context = tags.count('-'), tags.count('+'), tags.count(' ')
    if (deleted, added) != (file['deletions'], file['additions']):
        return None
    if (old_count, new_count) != (deleted + context, added + context):
        return None
    start = old + tags.index('-')
    return start, start + deleted - 1, '\n'.join(s[1:] for s in lines[1:] if s.startswith('+'))


def _instant(value):
    return datetime.datetime.strptime(value, '%Y-%m-%dT%H:%M:%SZ')


def _matches(comment, login, parent, filename, edit, when):
    user = comment.get('user') or {}
    start, end, replacement = edit
    if (user.get('type') != 'User' or not user.get('id') or not comment.get('node_id')
            or user.get('login') != login or not comment.get('pull_request_review_id')
            or comment.get('in_reply_to_id') or comment.get('side') != 'RIGHT'
            or (start != end and comment.get('start_side') != 'RIGHT')
            or comment.get('original_commit_id') != parent or comment.get('path') != filename
            or comment.get('original_line') != end
            or (comment.get('original_start_line') or end) != start):
        return False
    if not (_instant(comment['created_at']) <= _instant(comment['updated_at']) <= when):
        return False
    # Accept plain surrounding prose, not nested examples or hidden HTML.
    body = comment['body'].replace('\r\n', '\n')
    if body.count('```') != 2 or '~~~' in body or '<' in body.split('```', 1)[0]:
        return False
    block = re.search(r'(?ms)^```suggestion\n(.*?)\n```$', body)
    return block is not None and block[1] == replacement


def _verified(finding, repo, repo_id, opener_id, read, comments):
    oid = finding['commit']
    if not re.fullmatch('[a-f0-9]{40}', oid):
        return False
    record = read('GET', f'/repos/{repo}/commits/{oid}')
    commit = record['commit']
    verification = commit['verification']
    if (record['sha'] != oid or verification['verified'] is not True
            or verification['reason'] != 'valid' or record['committer']['login'] != 'web-flow'
            or len(record['parents']) != 1 or len(record['files']) != 1):
        return False
    credit = CREDIT.fullmatch(commit['message'])
    if not credit:
        return False
    line = commit['message'].split('\n')[2]
    digest = hashlib.sha256(('email-address\0<commit-message>\0' + line).encode()).hexdigest()
    if digest != finding['fingerprint']:
        return False
    file = record['files'][0]
    edit = _replacement(file)
    if not edit:
        return False
    when = _instant(commit['committer']['date'])
    matching = [c for c in comments() if _matches(
        c, credit['login'], record['parents'][0]['sha'], file['filename'], edit, when)]
    if len(matching) != 1:
        return False
    comment = matching[0]
    owner, name = repo.split('/')
    response = read('POST', '/graphql', {'query': QUERY, 'variables': {
        'owner': owner, 'name': name, 'oid': oid, 'comment': comment['node_id']}})
    if response.get('errors'):
        return False
    node = response['data']['node']
    if (node['id'] != comment['node_id'] or node['lastEditedAt'] is not None
            or node['editor'] is not None or _instant(node['publishedAt']) > when):
        return False
    repository = response['data']['repository']
    obj = repository['object']
    signature = obj['signature']
    authors = obj['authors']
    if (repository['databaseId'] != repo_id or obj['oid'] != oid
            or signature['isValid'] is not True or signature['wasSignedByGitHub'] is not True
            or signature['state'] != 'VALID' or authors['totalCount'] != 2 or len(authors['nodes']) != 2):
        return False
    primary, actor = authors['nodes']
    reviewer = actor['user']
    if (not reviewer or not reviewer['databaseId'] or not record['author']['id']
            or primary['user']['databaseId'] != record['author']['id']
            or reviewer['databaseId'] in (record['author']['id'], opener_id)
            or reviewer['databaseId'] != comment['user']['id']
            or actor['email'] != credit['email'] or reviewer['login'] != credit['login']
            or credit['name'] not in (reviewer['login'], reviewer.get('name'))):
        return False
    return True


def verify(report, repo, repo_id, number, opener_id, read):
    """Remove only proven email signals. Incomplete evidence never grants an exception."""
    findings = report['findings']
    candidates = [i for i, item in enumerate(findings) if (
        item.get('kind') == 'email-address' and item.get('origin') == 'commit-message'
        and item.get('file_id') == MESSAGE_ID and item.get('line') == 3)]
    if not opener_id or not candidates or len(candidates) > MAX_CREDITS:
        return report
    pages = {}

    def comments():
        for page in range(1, MAX_PAGES + 1):
            if page not in pages:
                pages[page] = read('GET', f'/repos/{repo}/pulls/{number}/comments?per_page=100&page={page}')
            yield from pages[page]
            if len(pages[page]) < 100:
                return

    verified = {i for i in candidates if _verified(findings[i], repo, repo_id, opener_id, read, comments)}
    return {**report, 'findings': [f for i, f in enumerate(findings) if i not in verified]}
