#!/usr/bin/env bash
# CI-only signer. Never place private material in the checkout or release.
set -euo pipefail
package=${1:?Release archive required}
[[ -f "$package" && ! -L "$package" && ! -e "$package.sig" && ! -L "$package.sig" ]]
required=${REQUIRE_RELEASE_SIGNATURE:-false}
fingerprint=${RELEASE_SIGNING_PUBLIC_KEY_SHA256:-}
[[ "$required" == true || "$required" == false ]]
if [[ -z ${RELEASE_SIGNING_PRIVATE_KEY:-} ]]; then
    [[ "$required" == false && -z "$fingerprint" ]] || { echo 'Required signing key missing' >&2; exit 1; }
    echo 'Release signing not configured'
    exit 0
fi
if [[ "$required" == true || -n "$fingerprint" ]]; then
    [[ "$fingerprint" =~ ^[0-9a-f]{64}$ ]] || { echo 'Expected public-key SHA256 missing or invalid' >&2; exit 1; }
fi
umask 077
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
printf '%s\n' "$RELEASE_SIGNING_PRIVATE_KEY" > "$work/key.pem"
unset RELEASE_SIGNING_PRIVATE_KEY
openssl pkey -in "$work/key.pem" -passin pass: -pubout -out "$work/public.pem"
actual=$(openssl pkey -pubin -in "$work/public.pem" -outform DER | sha256sum | cut -d ' ' -f1)
[[ -z "$fingerprint" || "$actual" == "$fingerprint" ]] || { echo 'Signing key fingerprint mismatch' >&2; exit 1; }
openssl dgst -sha256 -sign "$work/key.pem" -passin pass: -out "$work/package.sig" "$package"
openssl dgst -sha256 -verify "$work/public.pem" -signature "$work/package.sig" "$package"
# Exclusive creation: never overwrite an existing signature.
(set -o noclobber; cat "$work/package.sig" > "$package.sig")
printf 'Release signature verified; public-key SHA256: %s\n' "$actual"
