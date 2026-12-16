#!/bin/bash
# SPDX-License-Identifier: Apache-2.0
set -euo pipefail
[[ $EUID != 0 && ! -e /run/.containerenv ]] || { echo 'Run as your normal user on SteamOS, not sudo.' >&2; exit 1; }
grep -Eqi '^ID="?steamos"?$' /etc/os-release || { echo 'SteamOS required.' >&2; exit 1; }
[[ $# -le 1 && ${1:-} =~ ^(--dev)?$ ]] || { echo 'Usage: bash install.sh [--dev]' >&2; exit 1; }
SRC=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)/owo
B="$HOME/.local/bin"; P="$B/pkg"; O="$B/owo"; S="$HOME/.local/state/pkg"
mkdir -p "$B" "$S"
exec 8>"$S/lock"
flock -n 8 || { echo 'An existing pkg/owo operation is running. Finish it first.' >&2; exit 1; }
MIGRATE=0; UPGRADE=0; UUID=''
if [[ -e "$O" || -L "$O" ]]; then
    [[ ${1:-} == --dev && -f "$O" && ! -L "$O" ]] && grep -Fqx "REPO='Phsphorus/OwO-Manager'" "$O" || { echo 'Existing owo found. Use owo self-update, or --dev with a reviewed local checkout.' >&2; exit 1; }
    UPGRADE=1
elif [[ -e "$P" || -L "$P" ]]; then
    [[ -f "$P" && ! -L "$P" ]] && [[ $(sha256sum "$P" | cut -d' ' -f1) == a8f6965ae0bb8d56110c5d31af628b5e56825b686a73c1b157cdec39b99b9d57 ]] || { echo 'Unrecognized pkg executable; no migration performed.' >&2; exit 1; }
    MIGRATE=1
    ls -d "$HOME/.local/share/containers/storage/" /mnt/Linux/ >/dev/null
    UUID=$(findmnt -n -o UUID -T /mnt/Linux)
    [[ $UUID =~ ^[0-9a-fA-F-]{36}$ && $(findmnt -n -o FSTYPE -T /mnt/Linux) == ext4 && $(findmnt -n -o UUID -T "$HOME/.local/share/containers/storage") == "$UUID" && $(findmnt -n -o FSROOT -T "$HOME/.local/share/containers/storage") == /Containers/storage ]] || { echo 'Required legacy HDD storage layout is not mounted; no migration performed.' >&2; exit 1; }
fi
python3 - "$SRC" "$UUID" "${1:-}" <<'PY'
import json, os, sys, tempfile, subprocess as sp
from pathlib import Path
src,uuid,dev=sys.argv[1:]
compile(Path(src).read_bytes(),src,'exec')
c=Path.home()/'.config/owo/config.json'; c.parent.mkdir(parents=True,exist_ok=True)
data=json.loads(c.read_text()) if c.exists() else {}
data.setdefault('auto_update',True)
if uuid:
    data['storage_uuid']=uuid
    if 'extra_mounts' not in data:
        rows=[]
        for label,name,mode in [('FilesA','FilesA','rw'),('FilesB replica','FilesB','ro'),('Games','Games','rw'),('Games1','Games1','rw')]:
            path=Path('/run/media')/Path.home().name/name
            r=sp.run(['findmnt','-n','-o','UUID','--mountpoint',str(path)],capture_output=True,text=True)
            if r.returncode==0 and r.stdout.strip(): rows.append(dict(label=label,path=str(path),uuid=r.stdout.strip(),mode=mode))
        data['extra_mounts']=rows
if dev=='--dev': data['auto_update']=False
fd,tmp=tempfile.mkstemp(dir=c.parent)
with os.fdopen(fd,'w') as f: json.dump(data,f,indent=2); f.write('\n')
os.replace(tmp,c)
PY
T=$(mktemp "$B/.owo-install.XXXXXX")
trap 'rm -f -- "$T" "${LINK:-}"' EXIT
install -m 0755 "$SRC" "$T"
if [[ $UPGRADE == 1 ]]; then
    backup=$(mktemp "$B/owo.pre-dev.XXXXXX"); cp -p "$O" "$backup"; echo "Previous owo saved: $backup"
elif [[ $MIGRATE == 1 ]]; then
    backup=$(mktemp "$B/pkg.pre-owo.XXXXXX"); cp -p "$P" "$backup"; echo "Previous pkg saved: $backup"
fi
mv -T "$T" "$O"
if [[ $MIGRATE == 1 ]]; then
    LINK=$(mktemp "$B/.pkg-link.XXXXXX"); rm "$LINK"; ln -s owo "$LINK"; mv -Tf "$LINK" "$P"
fi
# Fresh installs need the ordinary user bin directory in PATH, not a system-wide edit.
case "${SHELL##*/}" in
    bash) RC="$HOME/.bashrc";;
    zsh) RC="$HOME/.zshrc";;
    *) RC='';;
esac
if [[ -n "$RC" && ! -L "$RC" ]]; then
    grep -Fqx 'export PATH="$HOME/.local/bin:$PATH"' "$RC" 2>/dev/null || printf '\n# OwO Manager\nexport PATH="$HOME/.local/bin:$PATH"\n' >> "$RC"
fi
"$O" version
if [[ $MIGRATE == 1 || $UPGRADE == 1 ]]; then echo 'Existing registry, storage and exports preserved.'; fi
echo 'Open a new terminal (or export PATH="$HOME/.local/bin:$PATH"). Run owo install PACKAGE to start.'
