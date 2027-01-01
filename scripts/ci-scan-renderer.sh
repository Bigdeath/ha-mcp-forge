#!/usr/bin/env bash
# Scan the exact local image built by ci-smoke-renderer. No suppression list.
set -euo pipefail
IMAGE="${1:-forge-renderer-ci:local}"
# The package-manager scan does not cover every third-party browser advisory.
# Verify the actual installed browser against the official stable channel and NVD.
V="$(docker run --rm --network none --read-only --user 65534:65534 --cap-drop ALL --security-opt no-new-privileges:true --entrypoint dpkg-query "$IMAGE" -W -f='${Version}' google-chrome-stable)"
python3 - "$V" <<'PYBROWSER'
import json,re,sys,urllib.request,urllib.parse,time
version=sys.argv[1].split('-',1)[0]
assert re.fullmatch(r'\d+\.\d+\.\d+\.\d+',version),version
def get(url):
    for i in range(3):
        try:
            with urllib.request.urlopen(url,timeout=30) as r:return json.load(r)
        except Exception:
            if i==2:raise
            time.sleep(3)
data=get('https://versionhistory.googleapis.com/v1/chrome/platforms/linux/channels/stable/versions?page_size=10')
latest=max((v['version'] for v in data['versions']),key=lambda x:tuple(map(int,x.split('.'))))
print('Installed browser:',version,'Official stable:',latest)
assert version==latest,'Browser is behind the official stable version'
query=urllib.parse.urlencode({'cpeName':'cpe:2.3:a:google:chrome:'+version+':*:*:*:*:*:*:*','isVulnerable':'','resultsPerPage':2000})
result=get('https://services.nvd.nist.gov/rest/json/cves/2.0?'+query)
assert result['totalResults']==len(result['vulnerabilities']),'NVD incomplete'
blocked=[]
for item in result['vulnerabilities']:
    c=item['cve']; scores=[m['cvssData']['baseScore'] for group in c.get('metrics',{}).values() for m in group if 'baseScore' in m.get('cvssData',{})]
    print(c['id'],max(scores,default=-1))
    if not scores or max(scores)>=7.0:blocked.append(c['id'])
assert not blocked,'Browser CVE gate blocked: '+','.join(blocked)
print('PASS: current official stable browser, NVD high/critical query; not a guarantee of complete CVE coverage')
PYBROWSER
# Large browser layers can exhaust a small /tmp tmpfs. Scan on the
# repository's filesystem, with a unique, automatically removed workspace.
SOURCE_ROOT="$(cd "$(dirname -- "$0")/.." && pwd)"
WORK="$(mktemp -d "$SOURCE_ROOT/.forge-renderer-scan.XXXXXXXX")"
trap 'rm -rf -- "$WORK"' EXIT
export TMPDIR="$WORK"
case "$(uname -m)" in
  x86_64) PLATFORM=64bit; CHECKSUM=c9504e6ff8184b91e8e7266c84ad8538f76347f1e5488e07cb083855883cd9a6 ;;
  aarch64|arm64) PLATFORM=ARM64; CHECKSUM=fd74c0251b136a68532f1cdbe38c3a52c2da1b4f11b0b81f643babfbc36ca595 ;;
  *) echo "Unsupported scanner architecture" >&2; exit 1 ;;
esac
URL="https://github.com/aquasecurity/trivy/releases/download/v0.77.0/trivy_0.77.0_Linux-${PLATFORM}.tar.gz"
curl --fail --location --proto '=https' --tlsv1.2 --retry 2 --max-time 120 "$URL" -o "$WORK/trivy.tar.gz"
echo "$CHECKSUM  $WORK/trivy.tar.gz" | sha256sum -c -
tar -xzf "$WORK/trivy.tar.gz" -C "$WORK" trivy
# Preserve all severities and unfixed findings. Low and medium findings remain
# visible; high and critical package findings block release, even if unfixed.
"$WORK/trivy" --cache-dir "$WORK/cache" image --image-src docker --scanners vuln --pkg-types os,library --severity UNKNOWN,LOW,MEDIUM,HIGH,CRITICAL --exit-on-eol 1 --exit-code 0 --timeout 5m --ignorefile /dev/null --no-progress --format json --output "$WORK/results.json" "$IMAGE"
python3 "$(dirname -- "$0")/security-cve-gate.py" "$WORK/results.json"
