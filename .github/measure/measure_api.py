import json, os, re, shutil, signal, socket, statistics, subprocess, sys, time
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
GAP = float(os.environ.get('GAP_MS', '50')) / 1000
def stat(m, n):
    v, end = [], time.monotonic() + 40
    # request の間隔 (ms) は環境変数 GAP_MS で変える
    while len(v) < n and (time.monotonic() < end or len(v) < 3): v.append(req(m)[0]); time.sleep(GAP)
    v.sort(); return [len(v)] + [round(x, 2) for x in (statistics.mean(v), statistics.median(v), v[int(len(v) * .9) - 1], v[-1])]
def blocked(pid):
    # pane.list を続けて send する間の main thread の stack を 5 秒記録し、foreground_process_group_id() を実行していた割合 (%) を返す
    out = HFP + '/sample.txt'; p = subprocess.Popen(['/usr/bin/sample', str(pid), '5', '-file', out], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    end = time.monotonic() + 60
    while p.poll() is None and time.monotonic() < end: req('pane.list')
    try: p.wait(60)
    except subprocess.TimeoutExpired: p.kill(); p.wait(); return None
    if not os.path.exists(out): return None
    total = hit = 0; main = False; inside = None
    for l in open(out, errors='replace'):
        m = re.match(r'[ +!:|]*(\d+) (.*)', l)
        if not m: continue
        if m[2].startswith('Thread_'):
            main = 'main' in m[2]; inside = None
            if main: total = int(m[1])
        elif main:
            # 数えた関数から呼ばれた関数は、もう一度数えない
            if inside is not None and m.start(1) > inside: continue
            inside = None
            if 'foreground_process_group_id' in m[2]: hit += int(m[1]); inside = m.start(1)
    os.unlink(out); return [total, hit]
# CPU を使い続ける process の数。PTY actor の thread が実行されるまでの時間を延ばす
# 値は CPU 1 つあたりの数
BURNERS = {'C': 4, 'D': 16, 'E': 60, 'G': 16, 'H': 80}
# G の process は、計算と 1 ms の sleep を繰り返す。sleep から戻る process が多いと、thread が実行されるまでの時間が延びる
BUSY = {'G': 'while (1) { for (my $i = 0; $i < 200000; $i++) {} select(undef, undef, undef, 0.001) }'}
# F は、CPU を使う process の代わりに、全部の pane が sleep せずに文字を出力し続ける
FLOOD = """perl -e 'while (1) { print "x" x 120, "\\n" }'"""
def cpu_idle():
    # CPU の空きの割合。0 に近いと、CPU を使い切っている
    out = subprocess.run(['top', '-l', '2', '-n', '0', '-s', '5'], capture_output=True, text=True, timeout=90).stdout
    return [x for x in out.splitlines() if x.startswith('CPU usage')][-1]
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
        if kind in 'BCDEFGH':
            for x in ids: cli('pane', 'run', x, FLOOD if kind == 'F' else LOOP)
        burners += [subprocess.Popen(['/usr/bin/perl', '-e', BUSY.get(kind, 'while (1) {}')]) for _ in range(BURNERS.get(kind, 0) * os.cpu_count())]
        time.sleep(15 if burners or kind == 'F' else 3)
        # 途中で失敗しても値が残るように、測るたびに出力する
        def put(**kw): print(json.dumps(dict(run=f'{kind}-{build}-{i}', panes=tabs, **kw)), flush=True)
        put(load=[round(x, 1) for x in os.getloadavg()])
        # ping は pane を調べないので、pane.list との差が pane を調べる時間になる
        put(ping=stat('ping', 200)); put(list=stat('pane.list', 200)); put(ping2=stat('ping', 200))
        # foreground_cwd が無い pane の数。変更前は、PTY actor の response が 1 秒以内に届かない pane も数に入る
        put(missing=[sum(1 for x in req('pane.list')[1]['result']['panes'] if not x.get('foreground_cwd')) for _ in range(3)])
        for name, f in (('cpu', cpu_idle), ('blocked', lambda: blocked(p.pid))):
            try: put(**{name: f()})
            except Exception as e: put(**{name: repr(e)[:200]})
    finally:
        for b in burners: b.kill()
        for b in burners: b.wait()
        try: cli('server', 'stop')
        except Exception as e: print('stop', e, flush=True)
        try: p.wait(20)
        except subprocess.TimeoutExpired: p.terminate(); p.wait(10)
# step が止められたときも、finally で CPU を使う process を終了させる
def stop(*_): raise KeyboardInterrupt
signal.signal(signal.SIGTERM, stop)
runs, tabs = int(sys.argv[1]), int(sys.argv[2])
# 残りの時間が 1 組分に足りないときは、新しい組を始めずに終わる
start, limit, longest = time.monotonic(), float(sys.argv[4]) * 60, 0
for i in range(1, runs + 1):
    for kind in sys.argv[3]:
        begun = time.monotonic()
        if begun - start + longest > limit: print(json.dumps(dict(run=f'{kind}-{i}', skipped='time limit')), flush=True); continue
        for build in (('before', 'after') if i % 2 else ('after', 'before')):
            # 1 つの条件が失敗しても、次の条件を測る
            try: run(kind, build, i, tabs)
            except (Exception, SystemExit) as e: print(json.dumps(dict(run=f'{kind}-{build}-{i}', failed=repr(e)[:300])), flush=True)
        longest = max(longest, time.monotonic() - begun)
print('MEASURE-DONE', flush=True)
