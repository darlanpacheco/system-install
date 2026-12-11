#!/usr/bin/env bash

read -r -p "device: " device
read -r -p "username: " username
read -r -p "password: " password
read -r -p "root password: " password_root
read -r -p "template: " template
read -r -p "gpu: " gpu

if [[ "${template}" != "console" ]]; then
	read -r -p "name: " name
	read -r -p "email: " email
fi

if [[ "${device}" =~ [0-9]$ ]]; then
	part_prefix="p"
else
	part_prefix=""
fi

swap_partition="${device}${part_prefix}1"
boot_partition="${device}${part_prefix}2"
root_partition="${device}${part_prefix}3"

wipefs --all --force "${device}"
cat <<EOF | sfdisk --force "${device}"
label: gpt
size=16GiB, type=swap
size=512MiB, type=uefi
size=+, type=linux
EOF

mkswap "${swap_partition}"
mkfs.vfat "${boot_partition}"
mkfs.btrfs "${root_partition}"

swapon "${swap_partition}"
mount "${root_partition}" /mnt
mkdir -p /mnt/boot/efi
mount "${boot_partition}" /mnt/boot/efi

pacstrap -K /mnt base base-devel linux linux-lts linux-firmware efibootmgr grub networkmanager

genfstab -U /mnt >>/mnt/etc/fstab

mkdir -p /mnt/softwares
echo "${username}" >/mnt/softwares/username
echo "${password}" >/mnt/softwares/password
echo "${password_root}" >/mnt/softwares/password_root
echo "${name}" >/mnt/softwares/name
echo "${email}" >/mnt/softwares/email
echo "${template}" >/mnt/softwares/template
echo "${gpu}" >/mnt/softwares/gpu

for file in ./bin/*; do
	filename=$(basename "${file}")
	target="${filename%.*}"

	# docs não são instalados; ui.py é biblioteca (importada pelos outros), fica com a extensão
	[[ "${filename}" == *.md ]] && continue
	if [[ "${filename}" == "ui.py" ]]; then
		cp "${file}" /mnt/usr/bin/ui.py
		continue
	fi

	cp -r "${file}" "/mnt/usr/bin/${target}"
done
cp -r ./chroot.sh /mnt/softwares
cp -r ./boot.sh /mnt/softwares
cp -r ./dotfiles.sh /mnt/softwares
cp -r ./packages.sh /mnt/softwares

arch-chroot /mnt /softwares/chroot.sh
