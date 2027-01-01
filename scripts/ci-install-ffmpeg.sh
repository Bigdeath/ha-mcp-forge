#!/usr/bin/env bash
# CI only: keep actual FFmpeg audio tests; avoid hanging on one runner mirror.
set -euo pipefail
if command -v ffmpeg >/dev/null 2>&1 && ffmpeg -version >/dev/null 2>&1; then
  ffmpeg -version
  exit 0
fi
apt_options=(-o Acquire::http::Timeout=15 -o Acquire::https::Timeout=15 -o Acquire::Retries=1)
download_ffmpeg() {
  timeout 90s sudo apt-get "${apt_options[@]}" update &&
    timeout 120s sudo apt-get "${apt_options[@]}" install --download-only -y --no-install-recommends ffmpeg
}
if ! download_ffmpeg; then
  echo '::warning::Ubuntu package mirror was slow or unavailable; retrying with the official Ubuntu archive.'
  # Only the Azure Ubuntu archive URI is replaced on this ephemeral runner.
  # APT repository signature checks and Ubuntu distribution suites are unchanged.
  changed=false
  for source in /etc/apt/sources.list /etc/apt/sources.list.d/ubuntu.sources; do
    if [[ -f "$source" ]] && grep -qE 'https?://azure\.archive\.ubuntu\.com/ubuntu' "$source"; then
      sudo sed -i -E 's#https?://azure\.archive\.ubuntu\.com/ubuntu#https://archive.ubuntu.com/ubuntu#g' "$source"
      changed=true
    fi
  done
  if [[ "$changed" != true ]]; then echo 'No Azure Ubuntu archive source found; retrying the existing sources.'; fi
  download_ffmpeg
fi
# Never interrupt dpkg mid-install. Network fetches completed beforehand.
sudo apt-get "${apt_options[@]}" install --no-download -y --no-install-recommends ffmpeg
ffmpeg -version
