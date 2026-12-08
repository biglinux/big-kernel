#!/bin/bash
# Creates the BigLinux Secure Boot keys. Run it on a machine you trust, never
# in CI:
#
#   make-keys.sh ca DIR [NAME]          the CA users enroll as their MOK
#   make-keys.sh signing DIR [NAME]     a signing key the CA certifies, for CI
#
# DIR holds the CA (biglinux-secureboot-ca.key and .crt) and receives the
# signing key and certificate. Users enroll the CA once; shim then trusts
# anything signed by a key the CA certified, so a new signing key reaches
# every machine with the next packages and no new enrollment. The CA's
# private key signs certificates only and must stay offline; the signing key
# goes to CI as the SECUREBOOT_SIGNING_KEY secret, and both certificates are
# committed next to this script. secureboot/README.md has the full procedure.
#
# NAME is the common-name prefix, "BigLinux Secure Boot" by default; tests
# pass another one.

set -euo pipefail

command=${1:?usage: make-keys.sh ca|signing DIR [NAME]}
dir=${2:?usage: make-keys.sh ca|signing DIR [NAME]}
name=${3:-BigLinux Secure Boot}
ca_key=$dir/biglinux-secureboot-ca.key
ca_crt=$dir/biglinux-secureboot-ca.crt
umask 077
mkdir -p "$dir"

case $command in
ca)
	[[ -e $ca_key ]] && { echo "make-keys.sh: $ca_key exists; a new CA means every user enrolls again" >&2; exit 1; }
	# Twenty years: the CA outlives many signing keys, and replacing it needs
	# every user at the blue screen again. openssl asks for a passphrase and
	# keeps the key encrypted with it, on the disk and in its backups.
	openssl req -new -x509 -newkey rsa:4096 -sha256 -days 7305 \
		-subj "/CN=$name CA" -keyout "$ca_key" -out "$ca_crt" \
		-addext 'basicConstraints=critical,CA:TRUE,pathlen:0' \
		-addext 'keyUsage=critical,keyCertSign,cRLSign' \
		-addext 'subjectKeyIdentifier=hash'
	chmod 644 "$ca_crt"
	echo "CA created: keep $ca_key offline; commit $ca_crt as secureboot/biglinux-secureboot-ca.crt"
	;;
signing)
	[[ -r $ca_key && -r $ca_crt ]] || { echo "make-keys.sh: $dir has no CA; run make-keys.sh ca $dir first" >&2; exit 1; }
	key=$dir/biglinux-secureboot-signing.key
	crt=$dir/biglinux-secureboot-signing.crt
	[[ -e $key ]] && { echo "make-keys.sh: $key exists; delete it to make a new one" >&2; exit 1; }
	# Revoking the old key (secureboot/README.md) needs its certificate.
	[[ -e $crt ]] && { echo "make-keys.sh: $crt exists; rename it (keep it) to make a new one" >&2; exit 1; }
	extensions=$(mktemp)
	trap 'rm -f "$extensions" "$dir/signing.csr"' EXIT
	# Code signing, without the module-only purpose (1.3.6.1.4.1.2312.16.1.2):
	# shim skips a certificate that has it when it checks MokListX, so the key
	# could not be revoked there. The kernel checks no purpose on modules.
	printf '%s\n' 'basicConstraints=critical,CA:FALSE' \
		'keyUsage=critical,digitalSignature' \
		'extendedKeyUsage=codeSigning' \
		'subjectKeyIdentifier=hash' 'authorityKeyIdentifier=keyid' >"$extensions"
	printf -v year '%(%Y)T' -1
	openssl req -new -newkey rsa:4096 -noenc -sha256 -subj "/CN=$name Signing $year" \
		-keyout "$key" -out "$dir/signing.csr"
	# Five years, renewed with a new signing key well before it ends.
	openssl x509 -req -in "$dir/signing.csr" -CA "$ca_crt" -CAkey "$ca_key" -CAcreateserial \
		-sha256 -days 1826 -extfile "$extensions" -out "$crt"
	chmod 644 "$crt"
	echo "Signing key created: $key goes to CI (SECUREBOOT_SIGNING_KEY); commit $crt as secureboot/biglinux-secureboot-signing.crt"
	;;
*)
	echo "usage: make-keys.sh ca|signing DIR [NAME]" >&2
	exit 2
	;;
esac
