"""Python 3.10+, no dependencies. Expose only on a private monitoring network."""
import os, time, json, logging, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.request import Request, build_opener, HTTPRedirectHandler
from urllib.parse import quote, urlencode

PROM = os.environ['PROM_URL'].rstrip('/')
GL = os.environ['GITLAB_URL'].rstrip('/')
if not GL.startswith('https://'):
    raise ValueError('Use HTTPS for GitLab')
from pathlib import Path
TOKEN = Path('/run/secrets/gitlab_token').read_text().strip() if not os.getenv('GITLAB_TOKEN') else os.environ['GITLAB_TOKEN']
if not TOKEN:
    raise ValueError('Empty GitLab token')
logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
SEL = 'job="gitlab-pipeline",kind="tag",ref!=""'
QUERY = f'''max by(project,ref) (gitlab_ci_pipeline_id{{{SEL}}})
and on(project,ref) (gitlab_ci_pipeline_status{{{SEL},status="failed"}} == 1)
and on(project,ref) (gitlab_ci_pipeline_timestamp{{{SEL}}} >= time() - {int(os.getenv('LOOKBACK_SECONDS','86400'))})'''
class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args):
        return None
client = build_opener(NoRedirect)
def get(url, headers):
    with client.open(Request(url,headers=headers),timeout=12) as response:
        return json.load(response)

def jobs(project,pid):
    url = GL+'/api/v4/projects/'+quote(project,safe='')+'/pipelines/'+str(pid)+'/jobs?scope%5B%5D=failed&per_page=100&page='
    page = 1
    while True:
        batch = get(url+str(page),{'PRIVATE-TOKEN':TOKEN})
        for item in batch:
            if item['status']=='failed' and not item.get('allow_failure',False):
                yield item
        if len(batch)<100:
            return
        page += 1

def escape(text):
    return str(text).replace('\\','\\\\').replace('\n','\\n').replace('"','\\"')

def metric(project,ref,pid,item):
    labels = dict(project=project,ref=ref,status='failed',b_failed_job=item['name'],c_stage=item['stage'],d_reason=item.get('failure_reason') or '—',ci_job_id=item['id'])
    return 'ci_failed_job_pipeline_id{'+','.join(f'{k}="{escape(v)}"' for k,v in labels.items())+'} '+str(pid)

cache = {}
body = b'ci_job_collector_ok 0\n'
def refresh():
    global body
    rows = get(PROM+'/api/v1/query?'+urlencode({'query':QUERY}),{})['data']['result']
    updated = {}
    ok = 1
    for row in rows:
        key = (row['metric']['project'],row['metric']['ref'],int(row['value'][1]))
        if key in cache and cache[key][0]>time.monotonic():
            updated[key] = cache[key]
            continue
        project,ref,pid = key
        try:
            lines = [metric(project,ref,pid,j) for j in jobs(project,pid)]
            updated[key] = (time.monotonic()+120,lines)
        except Exception as exc:
            logging.warning('Pipeline %s: %s',pid,exc)
            ok = 0
    cache.clear()
    cache.update(updated)
    lines = [line for _,group in cache.values() for line in group]
    logging.info('Failed pipelines=%s, jobs=%s, collector_ok=%s', len(rows), len(lines), ok)
    body = ('\n'.join([f'ci_job_collector_ok {ok}', f'ci_job_collector_pipelines {len(rows)}', f'ci_job_collector_jobs {len(lines)}', f'ci_job_collector_last_refresh_seconds {int(time.time())}']+lines)+'\n').encode()

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path!='/metrics':
            return self.send_error(404)
        data = body
        self.send_response(200)
        self.send_header('Content-Type','text/plain; version=0.0.4; charset=utf-8')
        self.send_header('Content-Length',str(len(data)))
        self.end_headers()
        self.wfile.write(data)

if __name__=='__main__':
    server = ThreadingHTTPServer((os.getenv('BIND','127.0.0.1'),9785),Handler)
    threading.Thread(target=server.serve_forever,daemon=True).start()
    while True:
        try:
            refresh()
        except Exception as exc:
            logging.error('Refresh: %s',exc)
            body = b'ci_job_collector_ok 0\n'
        time.sleep(30)
