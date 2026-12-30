"""GitLab tag creation events -> Prometheus. Python 3.10+, no dependencies."""
import datetime as dt
import json
import logging
import os
import re
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, quote, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

BASE = os.environ['GITLAB_URL'].rstrip('/')
if urlsplit(BASE).scheme != 'https' or not urlsplit(BASE).hostname or urlsplit(BASE).username:
    raise SystemExit('GITLAB_URL must be an HTTPS URL without credentials')
TOKEN = (Path(os.environ['GITLAB_TOKEN_FILE']).read_text() if os.getenv('GITLAB_TOKEN_FILE')
         else os.environ['GITLAB_TOKEN']).strip()
if not TOKEN:
    raise SystemExit('Missing GitLab token')
INTERVAL = max(60, int(os.getenv('POLL_SECONDS', '900')))
DB = os.getenv('STATE_FILE', 'gitlab-tags.sqlite')
ERRORS = (OSError, ValueError, KeyError, TypeError, RuntimeError)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # Never forward the private token to a redirect target.


client = build_opener(NoRedirect())


def fetch(path, params):
    req = Request(BASE + '/api/v4/' + path + '?' + urlencode(params),
                  headers={'PRIVATE-TOKEN': TOKEN, 'Accept': 'application/json'})
    for attempt in range(4):
        try:
            with client.open(req, timeout=45) as response:
                rows = json.load(response)
                if not isinstance(rows, list):
                    raise ValueError('Expected a GitLab list response')
                return rows, response.headers
        except HTTPError as exc:
            if attempt == 3 or exc.code not in (429, 500, 502, 503, 504):
                raise
            retry = exc.headers.get('Retry-After', '')
            delay = min(300, int(retry)) if retry.isdigit() else 3 * 2**attempt
        except (URLError, TimeoutError):
            if attempt == 3:
                raise
            delay = 3 * 2**attempt
        time.sleep(delay)


def projects():
    last = 0
    while True:
        params = dict(simple='true', per_page=100, pagination='keyset', order_by='id', sort='asc')
        if last:
            params['id_after'] = last
        rows, headers = fetch('projects', params)
        for row in rows:
            if row['id'] <= last:
                raise RuntimeError('Expected ascending keyset pagination for projects')
            last = row['id']
            yield row
        if not rows or (len(rows) < 100 and 'rel="next"' not in headers.get('Link', '')):
            break


def sync_project(db, p):
    pid = p['id']
    old = db.execute('SELECT watermark FROM projects WHERE id=?', (pid,)).fetchone()
    watermark = old[0] if old else 0
    newest = watermark
    params = dict(action='pushed', sort='desc', per_page=100, page=1)
    if watermark:
        # GitLab's `after` date is exclusive. Include the previous UTC day too.
        day = dt.datetime.fromtimestamp(watermark, dt.timezone.utc).date()
        params['after'] = (day - dt.timedelta(days=2)).isoformat()
    previous_page = None
    while True:
        rows, headers = fetch(f'projects/{pid}/events', params)
        if rows and rows[0]['id'] == previous_page:
            raise RuntimeError('GitLab repeated an events page')
        if rows:
            previous_page = rows[0]['id']
        for event in rows:
            stamp = dt.datetime.fromisoformat(event['created_at'].replace('Z', '+00:00')).timestamp()
            newest = max(newest, stamp)
            data = event.get('push_data') or {}
            if data.get('ref_type') != 'tag' or data.get('action') != 'created':
                continue
            user = event.get('author_username') or (event.get('author') or {}).get('username')
            if not data.get('ref') or not user:
                continue  # Bulk events may have no individual ref. Don't infer one.
            db.execute('INSERT OR REPLACE INTO events VALUES(?,?,?,?,?,?)',
                       (pid, event['id'], user, data['ref'], (data.get('commit_to') or '')[:12], stamp))
        if not rows or (watermark and stamp < watermark - 300):
            break
        next_page = headers.get('X-Next-Page')
        link = re.search(r'<([^>]+)>;\s*rel="next"', headers.get('Link', ''))
        if not next_page and link:
            next_page = parse_qs(urlsplit(link.group(1)).query).get('page', [''])[0]
        if next_page:
            if int(next_page) <= params['page']:
                raise RuntimeError('Invalid next page')
            params['page'] = int(next_page)
        elif next_page is None and len(rows) == 100:
            params['page'] += 1
        else:
            break
    db.execute('INSERT OR REPLACE INTO projects VALUES(?,?,?,1)', (pid, p['path_with_namespace'], newest))


def escape(value):
    return str(value).replace('\\', '\\\\').replace('"', '\\"').replace('\n', '\\n')


def snapshot(db):
    lines = ['# HELP gitlab_tag_creation_timestamp_seconds Unix time of each observed new Git tag push.',
             '# TYPE gitlab_tag_creation_timestamp_seconds gauge']
    for path, eid, user, tag, sha, stamp in db.execute('''
        SELECT p.path,e.eid,e.username,e.tag,e.sha,e.stamp FROM events e
        JOIN projects p ON e.pid=p.id WHERE p.visible=1'''):
        namespace, repo = path.rsplit('/', 1)
        url = BASE + '/' + quote(path, safe='/') + '/-/tags/' + quote(tag, safe='')
        labels = dict(event_id=eid, username=user, namespace=namespace, project=path,
                      repo=repo, tag=tag, sha=sha or '—', tag_url=url)
        text = ','.join(f'{k}="{escape(v)}"' for k, v in labels.items())
        lines.append('gitlab_tag_creation_timestamp_seconds{' + text + '} ' + str(stamp))
    return ('\n'.join(lines) + '\n').encode()


def init_db(db):
    db.executescript('''
        CREATE TABLE IF NOT EXISTS config(base TEXT PRIMARY KEY);
        CREATE TABLE IF NOT EXISTS projects(id INTEGER PRIMARY KEY,path TEXT,watermark REAL,visible INTEGER);
        CREATE TABLE IF NOT EXISTS events(pid INTEGER,eid INTEGER,username TEXT,tag TEXT,sha TEXT,stamp REAL,
                                          PRIMARY KEY(pid,eid));''')
    if db.execute('SELECT 1 FROM config WHERE base != ?', (BASE,)).fetchone():
        raise RuntimeError('Use a separate STATE_FILE for each GitLab instance')
    with db:
        db.execute('INSERT OR IGNORE INTO config VALUES(?)', (BASE,))


def scan(db):
    available = list(projects())
    with db:
        db.execute('UPDATE projects SET visible=0')
    failed = 0
    for p in available:
        try:
            with db:
                sync_project(db, p)
        except ERRORS as exc:
            failed += 1
            logging.warning('Project %s skipped: %s', p['id'], exc)
    logging.info('%d projects listed, %d skipped', len(available), failed)
    return snapshot(db), failed


def status(code, failed, timestamp):
    return (f'# TYPE gitlab_tag_collector_status gauge\ngitlab_tag_collector_status {code}\n'
            f'# TYPE gitlab_tag_collector_failed_projects gauge\ngitlab_tag_collector_failed_projects {failed}\n'
            f'# TYPE gitlab_tag_collector_last_scan_seconds gauge\ngitlab_tag_collector_last_scan_seconds {timestamp}\n').encode()


payload = status(2, 0, 0)


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path != '/metrics':
            self.send_error(404)
            return
        body = payload
        self.send_response(200)
        self.send_header('Content-Type', 'text/plain; version=0.0.4; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def main():
    global payload
    os.umask(0o077)
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    db = sqlite3.connect(DB)
    init_db(db)
    address = os.getenv('LISTEN_ADDRESS', '127.0.0.1'), int(os.getenv('PORT', '9427'))
    server = ThreadingHTTPServer(address, Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    logging.info('Listening on %s:%s; starting GitLab scan', *address)
    while True:
        try:
            body, failed = scan(db)
            payload = status(1 if failed else 0, failed, int(time.time())) + body
        except ERRORS as exc:
            logging.error('Scan failed: %s', exc)
            payload = status(3, 0, int(time.time()))
        time.sleep(INTERVAL)


if __name__ == '__main__':
    main()
