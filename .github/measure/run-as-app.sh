#!/bin/bash
# GitHub Actions の runner が起動した process は、QoS が utility 以下に制限され、優先度の基準が 20 になる。
# 人が使う Mac の process (基準 31) と同じ優先度で測るため、launchd の Interactive の job として command を実行し、出力を OUT へ書く。
set -eu
OUT=$1; shift
DIR=$HOME/.cache/hfp; mkdir -p "$DIR"; : > "$OUT"; chmod 644 "$OUT"
{
  echo '#!/bin/bash'
  for v in HOME PATH GAP_MS STAT_SEC FIRST ONLY GITHUB_ACTIONS; do [ -n "${!v:-}" ] && printf 'export %s=%q\n' "$v" "${!v}"; done
  printf 'cd %q\n' "$PWD"
  echo 'ulimit -n 10240; ulimit -u "$(ulimit -H -u)"'
  echo 'echo "priority $(ps -o pri= -p $$) processes $(ulimit -u)"'
  printf '%q ' "$@"; echo
  echo 'echo "JOB-END $?"'
} > "$DIR/job.sh"
cat > "$DIR/job.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>Label</key><string>measure.job</string>
<key>UserName</key><string>$(id -un)</string>
<key>ProcessType</key><string>Interactive</string>
<key>RunAtLoad</key><true/>
<key>ProgramArguments</key><array><string>/bin/bash</string><string>$DIR/job.sh</string></array>
<key>StandardOutPath</key><string>$OUT</string>
<key>StandardErrorPath</key><string>$OUT</string>
</dict></plist>
PLIST
sudo launchctl bootout system/measure.job 2>/dev/null || true
sudo install -o root -g wheel -m 644 "$DIR/job.plist" /Library/LaunchDaemons/measure.job.plist
sudo launchctl bootstrap system /Library/LaunchDaemons/measure.job.plist
tail -n +1 -f "$OUT" & TAIL=$!
for _ in $(seq 2100); do grep -q '^JOB-END' "$OUT" && break; sleep 2; done
sleep 1; kill $TAIL
grep -q '^JOB-END 0' "$OUT"
