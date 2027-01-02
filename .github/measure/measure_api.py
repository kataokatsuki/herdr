import fcntl, json, os, pty, re, shutil, signal, socket, statistics, struct, subprocess, sys, termios, threading, time
HFP = os.path.expanduser('~/.cache/hfp'); SOCK = HFP + '/h.sock'; HERE = os.path.dirname(os.path.abspath(__file__))
env = {k: v for k, v in os.environ.items() if not k.startswith('HERDR_') and k != 'SSH_AUTH_SOCK'}
env.update(HERDR_SOCKET_PATH=SOCK, XDG_CONFIG_HOME=HFP + '/config', HERDR_CONFIG_PATH=HERE + '/herdr-config.toml', SHELL='/bin/sh')
LOOP = """perl -e '$|=1; while (1) { print "x" x 120, "\\n"; select(undef, undef, undef, 0.02) }'"""
def req(method, params=None):
    t = time.perf_counter(); s = socket.socket(socket.AF_UNIX); s.settimeout(300); s.connect(SOCK)
    s.sendall((json.dumps({'id': 'm', 'method': method, 'params': params or {}}) + '\n').encode()); b = b''
    while not b.endswith(b'\n'):
        c = s.recv(1 << 20)
        if not c: break
        b += c
    s.close(); ms = (time.perf_counter() - t) * 1000; d = json.loads(b)
    if 'error' in d: raise SystemExit(d)
    return ms, d
GAP = float(os.environ.get('GAP_MS', '50')) / 1000
def stat(m, n, params=None):
    v, end = [], time.monotonic() + float(os.environ.get('STAT_SEC', '40'))
    # request の間隔 (ms) は環境変数 GAP_MS で変える
    while len(v) < n and (time.monotonic() < end or len(v) < 3): v.append(req(m, params)[0]); time.sleep(GAP)
    v.sort(); return [len(v)] + [round(x, 2) for x in (statistics.mean(v), statistics.median(v), v[int(len(v) * .9) - 1], v[-1])]
def split(n, params=None):
    # pane.list 1 回ごとに、server の main thread が CPU を使った時間と、使わなかった時間 (ms) を分ける
    # lookup は foreground process group の取得、other はそれ以外の処理。on は CPU を使った時間、off は使わなかった時間
    path = HFP + '/list.log'
    if os.path.exists(path): os.unlink(path)
    total = stat('pane.list', n)
    if not os.path.exists(path): return total, {}
    rows = [[int(x) / 1000 for x in l.split()] for l in open(path)]
    parts = dict(lookup_on=[r[3] for r in rows], lookup_off=[r[2] - r[3] for r in rows], other_on=[r[1] - r[3] for r in rows], other_off=[r[0] - r[2] - r[1] + r[3] for r in rows])
    return total, {k: [round(statistics.mean(v), 2), round(statistics.median(v), 2)] for k, v in parts.items()}
def kernel_stacks(pid):
    # 0.3 秒ごとに pane.list を send する間、main thread の user と kernel の stack を 2 ms ごとに 8 秒記録する
    # 実行中・実行できるが CPU が無い・lock を wait している、のどれかと、QoS と優先度が時刻の順に出る
    if not os.environ.get('GITHUB_ACTIONS'): return
    out = HFP + '/spindump.txt'; subprocess.run(['sudo', '-n', 'rm', '-f', out])
    p = subprocess.Popen(['sudo', '-n', '/usr/sbin/spindump', str(pid), '8', '2', '-onlyTarget', '-timeline', '-o', out], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    times = []; end = time.monotonic() + 15
    while p.poll() is None and time.monotonic() < end: times.append(round(req('pane.list')[0])); time.sleep(.3)
    p.wait(400); subprocess.run(['sudo', '-n', 'chmod', '644', out])
    show = False; lines = []
    for l in open(out, errors='replace'):
        if re.match(r'\s+Thread 0x', l): show = 'main' in l.lower() or not lines
        elif l.startswith('  Binary Images'): show = False
        if show: lines.append(l.rstrip()[:230])
    print('SPINDUMP-TIMES', times); print('\n'.join('SPINDUMP ' + l for l in lines[:1500]), flush=True)
def blocked(pid, load=True):
    # pane.list を続けて send する間の main thread の stack を 5 秒記録し、foreground_process_group_id() を実行していた割合 (%) を返す
    out = HFP + '/sample.txt'; p = subprocess.Popen(['/usr/bin/sample', str(pid), '5', '-file', out], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    end = time.monotonic() + 60
    while p.poll() is None and time.monotonic() < end:
        if load: req('pane.list')
        else: time.sleep(.1)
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
# R は Issue で報告された状態に、U は agent が 61 個で load average が CPU 1 つあたり約 10 の Mac に近づける。agent は terminal の title も書き直す。
# pane の多くは入力を待つ agent で、7 % の pane だけが 1 秒に 10 回、状態の行を書き直す
# 7 % は、多数の agent を動かしている Mac で、CPU を 1 % 以上使っていた agent の割合を数えた値
AGENT = """perl -e '$|=1; while (1) { $n++; print "\\e]0;", ($n % 2 ? "*" : "+"), " working\\a\\r\\e[2Kworking ", time; select(undef, undef, undef, 0.1) }'"""
# build は、C の file を clang で compile し続ける。数は、報告の load average 500〜900 (CPU 10 個) の下限に合わせ、CPU 1 つあたり 50 個にする
BUILDS = {'R': 50, 'U': 10, 'S': 10}
# S は U に、agent の hook が状態を Herdr へ送る request を加える。1 秒に 1 回送る thread を REPORTS 本動かす
# 状態が変わる request を受け取ると、server は画面全体を更新し、そのたびに全部の pane の PGID を取得する
REPORTS = int(os.environ.get('REPORTS', '5'))
def report(pane, stop, v):
    n = 0
    while not stop.is_set():
        n += 1
        try: v.append(req('pane.report_agent', {'pane_id': pane, 'source': 'measure', 'agent': 'claude', 'state': 'working' if n % 2 else 'idle'})[0])
        except (Exception, SystemExit) as e: v.append(None); print('report', repr(e)[:200], flush=True); return
        stop.wait(1)
def renders():
    # HERDR_RENDER_PROF の log から、画面全体の更新 1 回の時間を集計する。[記録した秒数, 回数, 平均 ms, 最大 ms]
    sec = count = total = top = 0
    for d, _, fs in os.walk(HFP + '/config'):
        for f in fs:
            if not f.endswith('.log'): continue
            for l in open(os.path.join(d, f), errors='replace'):
                m = re.search(r'full_render\.total=count:(\d+) avg_us:(\d+) max_us:(\d+)', re.sub(r'\x1b\[[0-9;]*m', '', l))
                if m: sec += 1; count += int(m[1]); total += int(m[1]) * int(m[2]); top = max(top, int(m[3]))
    return [sec, count, round(total / count / 1000, 2) if count else None, round(top / 1000, 2)]
SCALE = float(os.environ.get('BUILDS_SCALE', '1'))
def attach(exe):
    # Herdr の client を、大きさ 200x50 の PTY で起動する。client があると、server は画面を更新するたびに pane の情報を取得する
    pid, fd = pty.fork()
    if pid == 0:
        os.chdir(HFP); os.execve(exe, [exe], dict(env, TERM='xterm-256color'))
    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack('HHHH', 50, 200, 0, 0)); got = [0]
    def drain():
        while True:
            try: b = os.read(fd, 1 << 16)
            except OSError: return
            if not b: return
            got[0] += len(b)
    threading.Thread(target=drain, daemon=True).start()
    return pid, fd, got
def build_source():
    with open(HFP + '/b.c', 'w') as f:
        for i in range(300): f.write(f'int f{i}(int *a, int n) {{ int s = {i}; for (int i = 0; i < n; i++) {{ s += a[i] * {i + 3}; if (s & 1) s ^= a[n - i - 1]; }} return s; }}\n')
def main_priority(pid):
    # pane.list を続けて send する間の main thread の優先度 (ps の PRI) を記録する
    stop = threading.Event(); out = []
    def load():
        while not stop.is_set(): req('pane.list'); time.sleep(GAP)
    t = threading.Thread(target=load); t.start()
    try:
        end = time.monotonic() + 30
        while time.monotonic() < end and len(out) < 40:
            lines = subprocess.run(['/bin/ps', '-M', '-p', str(pid)], capture_output=True, text=True, timeout=60).stdout.splitlines()
            col = lines[0].split().index('PRI') if lines else 0
            m = re.search(r'\b(\d+)[A-Z]\b', lines[1][lines[0].index('%CPU'):]) if len(lines) > 1 else None
            if m: out.append(int(m[1]))
            time.sleep(.3)
    finally: stop.set(); t.join()
    return sorted(out)
def cost(pid, gap):
    # pane.list を 200 回 send する間に、main thread と process 全体が使った CPU 時間 (ms) と、かかった時間 (ms) を比べる
    def used():
        lines = subprocess.run(['/bin/ps', '-M', '-p', str(pid)], capture_output=True, text=True, timeout=60).stdout.splitlines()[1:]
        each = [sum(int(m) * 60000 + float(s) * 1000 for m, s in re.findall(r'(\d+):(\d+\.\d+)', l)[:2]) for l in lines]
        return each[0], sum(each)
    a = used(); v = []
    for _ in range(200): v.append(req('pane.list')[0]); time.sleep(gap)
    b = used(); v.sort()
    # 20 ms を超えた request は、main thread が CPU の割り当てを wait した回として数える
    slow = [x for x in v if x > 20]
    return dict(main_cpu=round(b[0] - a[0]), all_cpu=round(b[1] - a[1]), wall=round(sum(v)), median=round(v[100], 2), slow=len(slow), slow_ms=round(sum(slow)), max=round(v[-1]))
def cpu_idle():
    # CPU の空きの割合。0 に近いと、CPU を使い切っている
    if sys.platform == 'linux': return 'idle ' + subprocess.run(['vmstat', '5', '2'], capture_output=True, text=True, timeout=90).stdout.splitlines()[-1].split()[14]
    out = subprocess.run(['top', '-l', '2', '-n', '0', '-s', '5'], capture_output=True, text=True, timeout=90).stdout
    return [x for x in out.splitlines() if x.startswith('CPU usage')][-1]
def run(kind, build, i, tabs):
    burners = []; client = None; halt = threading.Event(); reports = []
    # 名前の末尾が Q の測定では、server の main thread の QoS を USER_INTERACTIVE にする
    exe = f'{HFP}/herdr-{build.removesuffix("Q")}'; senv = dict(env, MEASURE_LIST_LOG=HFP + '/list.log', HERDR_RENDER_PROF='1', **({'MEASURE_MAIN_QOS': '1'} if build.endswith('Q') else {}))
    shutil.rmtree(HFP + '/config', ignore_errors=True); os.makedirs(HFP + '/config')
    if os.path.exists(SOCK): os.unlink(SOCK)
    def cli(*a): return subprocess.run([exe, *a], env=env, cwd=HFP, check=True, capture_output=True, text=True, timeout=60).stdout
    log = open(HERE + '/measure-server.log', 'w'); p = subprocess.Popen([exe, 'server'], env=senv, cwd=HFP, stdin=subprocess.DEVNULL, stdout=log, stderr=log)
    try:
        for _ in range(150):
            try: req('pane.list'); break
            except OSError: time.sleep(.2)
        cli('workspace', 'create')
        for _ in range(tabs - 1): cli('tab', 'create', '--no-focus')
        ids = [x['pane_id'] for x in req('pane.list')[1]['result']['panes']]
        if len(ids) != tabs: raise SystemExit(f'pane が {len(ids)} 個')
        if kind in 'RUS':
            client = attach(exe)
            for n, x in enumerate(ids): cli('pane', 'run', x, AGENT if n % 14 == 0 else 'cat')
            build_source()
            cc = subprocess.run(['/usr/bin/xcrun', '-f', 'clang'], check=True, capture_output=True, text=True).stdout.strip()
            burners += [subprocess.Popen(['/bin/sh', '-c', 'while :; do "$0" -O2 -c b.c -o /dev/null || sleep 1; done', cc], cwd=HFP, start_new_session=True, stderr=subprocess.DEVNULL) for _ in range(max(1, int(BUILDS[kind] * SCALE * os.cpu_count())))]
        if kind in 'BCDEFGH':
            for x in ids: cli('pane', 'run', x, FLOOD if kind == 'F' else LOOP)
        burners += [subprocess.Popen(['/usr/bin/perl', '-e', BUSY.get(kind, 'while (1) {}')]) for _ in range(BURNERS.get(kind, 0) * os.cpu_count())]
        if kind == 'S':
            for x in ids[1:REPORTS + 1]: threading.Thread(target=report, args=(x, halt, reports), daemon=True).start()
        time.sleep(60 if kind in 'RUS' else 15 if burners or kind == 'F' else 3)
        # 途中で失敗しても値が残るように、測るたびに出力する
        def put(**kw): print(json.dumps(dict(run=f'{kind}-{build}-{i}', panes=tabs, **kw)), flush=True)
        put(load=[round(x, 1) for x in os.getloadavg()])
        # ping は pane を調べないので、pane.list との差が pane を調べる時間になる
        if client:
            # 何もせずに 10 秒間、client が受け取った画面のデータの量と、その間の main thread の stack を記録する
            a = client[2][0]; time.sleep(10); put(screen_bytes=client[2][0] - a)
            for name in ('render', 'render2'): put(**{name: blocked(p.pid, False)})
            put(read=stat('pane.read', 200, {'pane_id': ids[1], 'source': 'visible'}))
        put(ping=stat('ping', 200)); total, parts = split(200); put(list=total); put(parts=parts)
        try: kernel_stacks(p.pid)
        except Exception as e: put(spindump=repr(e)[:300])
        put(ping2=stat('ping', 200))
        if kind in 'RUS': put(snapshot=stat('session.snapshot', 200))
        put(full_render=renders())
        if reports: v = sorted(x for x in reports if x is not None); put(report=[len(v), round(statistics.mean(v), 2), round(statistics.median(v), 2), round(v[int(len(v) * .9) - 1], 2), round(v[-1], 2)])
        # foreground_cwd が無い pane の数。変更前は、PTY actor の response が 1 秒以内に届かない pane も数に入る
        put(missing=[sum(1 for x in req('pane.list')[1]['result']['panes'] if not x.get('foreground_cwd')) for _ in range(3)])
        for name, f in () if kind in 'RUS' else (('cost0', lambda: cost(p.pid, 0)), ('cost50', lambda: cost(p.pid, .05)), ('cost0b', lambda: cost(p.pid, 0)), ('cost50b', lambda: cost(p.pid, .05)), ('cpu', cpu_idle), ('blocked', lambda: blocked(p.pid))):
            try: put(**{name: f()})
            except Exception as e: put(**{name: repr(e)[:200]})
    finally:
        halt.set()
        for b in burners:
            if kind in 'RUS': os.killpg(b.pid, signal.SIGKILL)
            else: b.kill()
        for b in burners: b.wait()
        if client:
            os.kill(client[0], signal.SIGKILL); os.waitpid(client[0], 0)
        if sys.exc_info()[1]: print('error', repr(sys.exc_info()[1])[:300], flush=True)
        try: cli('server', 'stop')
        except Exception as e: print('stop', e, flush=True)
        try: p.wait(20)
        except subprocess.TimeoutExpired: p.kill(); p.wait(60)
# step が止められたときも、finally で CPU を使う process を終了させる
def stop(*_): raise KeyboardInterrupt
signal.signal(signal.SIGTERM, stop)
runs, tabs = int(sys.argv[1]), int(sys.argv[2])
# 残りの時間が 1 組分に足りないときは、新しい組を始めずに終わる
start, limit, longest = time.monotonic(), float(sys.argv[4]) * 60, 0
ORDER = os.environ.get('ONLY', 'before,after,afterQ,beforeQ').split(',')
# 測る順番の影響を分けるため、環境変数 FIRST で始める位置を変える
first = int(os.environ.get('FIRST', '0'))
for i in range(first, first + runs):
    for kind in sys.argv[3]:
        begun = time.monotonic()
        if begun - start + longest > limit: print(json.dumps(dict(run=f'{kind}-{i}', skipped='time limit')), flush=True); continue
        for build in ORDER[i % len(ORDER):] + ORDER[:i % len(ORDER)]:
            # 1 つの条件が失敗しても、次の条件を測る
            try: run(kind, build, i, tabs)
            except (Exception, SystemExit) as e: print(json.dumps(dict(run=f'{kind}-{build}-{i}', failed=repr(e)[:300])), flush=True)
        longest = max(longest, time.monotonic() - begun)
print('MEASURE-DONE', flush=True)
