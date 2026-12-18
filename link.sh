#!/usr/bin/env bash
# Puts the programs of bin/ on the PATH of this machine: a link without extension in ~/.local/bin
# for every executable (dexplorer -> bin/dexplorer.py). Libraries (not executable) stay where they are.
# Run it again after adding a program. (install.sh does the same with a copy into /usr/bin.)

repo="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
target="${HOME}/.local/bin"
mkdir -p "${target}"

for file in "${repo}"/bin/*.py; do
	[[ -x "${file}" ]] || continue
	name="$(basename "${file%.py}")"
	ln -sfn "${file}" "${target}/${name}"
	echo "${name} -> ${file}"
done
