#!/usr/bin/env bash

userhome="/home/$(whoami)"
theme="adw-gtk3-dark"
template=$(cat /softwares/template)
gpu=$(cat /softwares/gpu)

source /softwares/packages.sh

pick() {
	local -n table="$1"
	local line
	local -a words
	local tags
	for line in "${table[@]}"; do
		read -ra words <<<"${line}"
		tags=" ${words[*]:2} "
		if [[ "${words[1]}" == "$2" && ("${tags}" == *" ${template} "* || "${tags}" == *" ${gpu} "*) ]]; then
			echo "${words[0]}"
		fi
	done
}

mapfile -t services_before < <(pick services before)

for service in "${services_before[@]}"; do
	sudo systemctl enable --now "${service}"
done

./dotfiles.sh

mapfile -t pacman < <(pick packages pacman)
mapfile -t nix < <(pick packages nix)
mapfile -t flatpak < <(pick packages flatpak)
mapfile -t services_now < <(pick services now)
mapfile -t services_user < <(pick services user)

if ((${#pacman[@]})); then
	sudo pacman -S --needed "${pacman[@]}"
fi

if ((${#nix[@]})); then
	sh <(curl --proto '=https' --tlsv1.2 -L https://nixos.org/nix/install) --daemon --yes
	. /nix/var/nix/profiles/default/etc/profile.d/nix-daemon.sh
	nix-env -iA "${nix[@]/#/nixpkgs.}"
fi

if ((${#flatpak[@]})); then
	flatpak install flathub -y "${flatpak[@]}"
	flatpak override --user --env=GTK_THEME=${theme}
	flatpak override --user --env=GTK_FONT_NAME="JetBrains Mono 12"
fi

for service in "${services_now[@]}"; do
	sudo systemctl enable --now "${service}"
done

for service in "${services_user[@]}"; do
	systemctl enable --user "${service}"
done

mkdir -p "${userhome}/Desktop" "${userhome}/Documents" "${userhome}/Downloads" "${userhome}/Music" "${userhome}/Videos"

sudo rm -rf /softwares
