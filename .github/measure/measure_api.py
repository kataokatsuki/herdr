import json, os, shutil, socket, statistics, subprocess, sys, time
HFP = os.path.expanduser('~/.cache/hfp'); SOCK = HFP + '/h.sock'; HERE = os.path.dirname(os.path.abspath(__file__))
env = {k: v for k, v in os.environ.items() if not k.startswith('HERDR_') and k != 'SSH_AUTH_SOCK'}
env.update(HERDR_SOCKET_PATH=SOCK, XDG_CONFIG_HOME=HFP + '/config', HERDR_CONFIG_PATH=HERE + '/herdr-config.toml', SHELL='/bin/sh')
LOOP = """perl -e '$|=1; while (1) { print "x" x 120, "\\n"; select(undef, undef, undef, 0.02) }'"""
def req(method):
    t = time.perf_counter(); s = socket.socket(socket.AF_UNIX); s.settimeout(300); s.connect(SOCK)
    s.sendall((json.dumps({'id': 'm', 'method': method, 'params': {}}) + '\n').encode()); b = b''
    while not b.endswith(b'\n'):
        c = s.recv(1 << 20)
        if not c: break
        b += c
    s.close(); ms = (time.perf_counter() - t) * 1000; d = json.loads(b)
    if 'error' in d: raise SystemExit(d)
    return ms, d
def stat(m, n):
    v, end = [], time.monotonic() + 120
    while len(v) < n and (time.monotonic() < end or len(v) < 5): v.append(req(m)[0])
    v.sort(); return [len(v)] + [round(x, 2) for x in (statistics.median(v), v[int(len(v) * .9) - 1], v[-1])]
# CPU を使い続ける process の数。PTY actor の thread が実行されるまでの時間を延ばす
BURNERS = {'C': 48, 'D': 150}
def run(kind, build, i, tabs):
    burners = []
    exe = f'{HFP}/herdr-{build}'; shutil.rmtree(HFP + '/config', ignore_errors=True); os.makedirs(HFP + '/config')
    if os.path.exists(SOCK): os.unlink(SOCK)
    def cli(*a): return subprocess.run([exe, *a], env=env, cwd=HFP, check=True, capture_output=True, text=True, timeout=60).stdout
    log = open(HERE + '/measure-server.log', 'w'); p = subprocess.Popen([exe, 'server'], env=env, cwd=HFP, stdin=subprocess.DEVNULL, stdout=log, stderr=log)
    try:
        for _ in range(150):
            try: req('pane.list'); break
            except OSError: time.sleep(.2)
        cli('workspace', 'create')
        for _ in range(tabs - 1): cli('tab', 'create', '--no-focus')
        ids = [x['pane_id'] for x in req('pane.list')[1]['result']['panes']]
        if len(ids) != tabs: raise SystemExit(f'pane が {len(ids)} 個')
        if kind in 'BCD':
            for x in ids: cli('pane', 'run', x, LOOP)
        burners += [subprocess.Popen(['/usr/bin/perl', '-e', 'while (1) {}']) for _ in range(BURNERS.get(kind, 0))]
        time.sleep(15 if burners else 3)
        print(json.dumps(dict(run=f'{kind}-{build}-{i}', panes=len(ids), list=stat('pane.list', 40), snap=stat('session.snapshot', 20), load=[round(x, 1) for x in os.getloadavg()])), flush=True)
    finally:
        for b in burners: b.kill()
        for b in burners: b.wait()
        try: cli('server', 'stop')
        except Exception as e: print('stop', e, flush=True)
        try: p.wait(20)
        except subprocess.TimeoutExpired: p.terminate(); p.wait(10)
runs, tabs = int(sys.argv[1]), int(sys.argv[2])
for kind in sys.argv[3]:
    for i in range(1, runs + 1):
        for build in ('before', 'after'): run(kind, build, i, tabs)
print('MEASURE-DONE', flush=True)
