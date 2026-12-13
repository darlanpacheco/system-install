#!/usr/bin/env bash

userhome="/home/$(whoami)"
theme="adw-gtk3-dark"
template=$(cat /softwares/template)
gpu=$(cat /softwares/gpu)

sudo systemctl enable --now NetworkManager

./dotfiles.sh

if [[ "${gpu}" == "nvidia" ]]; then
	sudo pacman -S --needed nvidia-open-lts \
		nvidia-open \
		nvidia-utils
elif [[ "${gpu}" == "amd" ]]; then
	sudo pacman -S --needed mesa \
		vulkan-radeon
elif [[ "${gpu}" == "intel" ]]; then
	sudo pacman -S --needed mesa \
		vulkan-intel
fi

source /softwares/packages.sh

pick() {
	local -n table="$1"
	local line
	local -a words
	for line in "${table[@]}"; do
		read -ra words <<<"${line}"
		if [[ "${words[1]}" == "$2" && " ${words[*]:2} " == *" ${template} "* ]]; then
			echo "${words[0]}"
		fi
	done
}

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
