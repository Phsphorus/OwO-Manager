#!/bin/bash
set -euo pipefail
[[ $EUID != 0 && ! -e /run/.containerenv ]] || { echo 'Run as your normal user on SteamOS, not sudo.' >&2; exit 1; }
grep -Eqi '^ID="?steamos"?$' /etc/os-release || { echo 'SteamOS required.' >&2; exit 1; }
[[ $# -le 1 && ${1:-} =~ ^(--dev)?$ ]] || { echo 'Usage: bash install.sh [--dev]' >&2; exit 1; }
SRC=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)/owo
B="$HOME/.local/bin"; P="$B/pkg"; O="$B/owo"; S="$HOME/.local/state/pkg"
mkdir -p "$B" "$S"
exec 8>"$S/lock"
flock -n 8 || { echo 'An existing pkg/owo operation is running. Finish it first.' >&2; exit 1; }
[[ ! -e "$O" && ! -L "$O" ]] || { echo 'owo already exists; refusing to overwrite your local copy.' >&2; exit 1; }
MIGRATE=0
if [[ -e "$P" || -L "$P" ]]; then
    [[ -f "$P" && ! -L "$P" ]] && [[ $(sha256sum "$P" | cut -d' ' -f1) == a8f6965ae0bb8d56110c5d31af628b5e56825b686a73c1b157cdec39b99b9d57 ]] || { echo 'Unrecognized pkg executable; no migration performed.' >&2; exit 1; }
    MIGRATE=1
fi
# Trigger the existing storage automount, then validate the volume.
ls -d "$HOME/.local/share/containers/storage/" >/dev/null
ls -d /mnt/Linux/ >/dev/null
UUID=$(findmnt -n -o UUID -T /mnt/Linux)
[[ $UUID =~ ^[0-9a-fA-F-]{36}$ && $(findmnt -n -o FSTYPE -T /mnt/Linux) == ext4 && $(findmnt -n -o UUID -T "$HOME/.local/share/containers/storage") == "$UUID" && $(findmnt -n -o FSROOT -T "$HOME/.local/share/containers/storage") == /Containers/storage ]] || { echo 'Required HDD storage layout is not mounted; no migration performed.' >&2; exit 1; }
python3 - "$SRC" "$UUID" "${1:-}" <<'PY'
import json, os, sys, tempfile, subprocess as sp
from pathlib import Path
src,uuid,dev=sys.argv[1:]
compile(Path(src).read_bytes(),src,'exec')
c=Path.home()/'.config/owo/config.json'; c.parent.mkdir(parents=True,exist_ok=True)
data=json.loads(c.read_text()) if c.exists() else {}
data.setdefault('auto_update',True); data['storage_uuid']=uuid
if dev=='--dev': data['auto_update']=False
# Preserve optional machine-specific health checks without publishing private disk IDs.
if 'extra_mounts' not in data:
    rows=[]
    for label,name,mode in [('FilesA','FilesA','rw'),('FilesB replica','FilesB','ro'),('Games','Games','rw'),('Games1','Games1','rw')]:
        path=Path('/run/media')/Path.home().name/name
        r=sp.run(['findmnt','-n','-o','UUID','--mountpoint',str(path)],capture_output=True,text=True)
        if r.returncode==0 and r.stdout.strip(): rows.append(dict(label=label,path=str(path),uuid=r.stdout.strip(),mode=mode))
    data['extra_mounts']=rows
fd,tmp=tempfile.mkstemp(dir=c.parent)
with os.fdopen(fd,'w') as f: json.dump(data,f,indent=2); f.write('\n')
os.replace(tmp,c)
PY
T=$(mktemp "$B/.owo-install.XXXXXX")
trap 'rm -f -- "$T" "${LINK:-}"' EXIT
install -m 0755 "$SRC" "$T"
if [[ $MIGRATE == 1 ]]; then
    backup=$(mktemp "$B/pkg.pre-owo.XXXXXX")
    cp -p "$P" "$backup"
    echo "Previous pkg saved: $backup"
fi
mv -T "$T" "$O"
if [[ $MIGRATE == 1 ]]; then
    LINK=$(mktemp "$B/.pkg-link.XXXXXX"); rm "$LINK"; ln -s owo "$LINK"; mv -Tf "$LINK" "$P"
fi
"$O" version
echo 'Existing package registry and exports preserved. Legacy pkg launchers remain compatible.'
echo 'Use owo config to inspect settings.'
