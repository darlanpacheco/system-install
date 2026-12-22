"""What the system tells about itself: /proc and /sys (cpu, memory, disks, network, temperatures, processes)."""

import glob
import os
import shutil
import threading
import time

import module_cli

TICKS = os.sysconf("SC_CLK_TCK")
PAGE = os.sysconf("SC_PAGE_SIZE")
REAL_FS = {"btrfs", "ext4", "ext3", "xfs", "vfat", "f2fs", "ntfs", "ntfs3", "exfat"}


def read(path, default=""):
    try:
        with open(path, errors="replace") as f:
            return f.read()
    except OSError:
        return default


def find_hwmon(*names):
    for d in sorted(glob.glob("/sys/class/hwmon/hwmon*")):
        if read(f"{d}/name").strip() in names:
            return f"{d}/temp1_input"
    return None


def read_temp(path):
    if not path:
        return None
    try:
        return int(read(path).strip()) / 1000
    except ValueError:
        return None


def cpu_times():
    result = []
    for line in read("/proc/stat").splitlines():
        if line.startswith("cpu"):
            parts = line.split()
            vals = list(map(int, parts[1:9]))
            result.append((parts[0], sum(vals), vals[3] + vals[4]))
    return result


def cpu_model():
    for line in read("/proc/cpuinfo").splitlines():
        if line.startswith("model name"):
            return line.split(":", 1)[1].strip().replace("(R)", "").replace("(TM)", "")
    return "CPU"


def cpu_freq():
    vals = []
    for f in glob.glob("/sys/devices/system/cpu/cpu[0-9]*/cpufreq/scaling_cur_freq"):
        try:
            vals.append(int(read(f).strip()))
        except ValueError:
            pass
    return sum(vals) / len(vals) / 1e6 if vals else None


def meminfo():
    info = {}
    for line in read("/proc/meminfo").splitlines():
        k, v = line.split(":", 1)
        info[k] = int(v.split()[0]) * 1024
    return info


def disk_list():
    seen, disks = {}, []
    for line in read("/proc/mounts").splitlines():
        dev, mnt, fs = line.split()[:3]
        if fs not in REAL_FS or not dev.startswith("/dev/"):
            continue
        if dev in seen and len(mnt) >= len(seen[dev]):
            continue
        seen[dev] = mnt
    for dev, mnt in seen.items():
        disks.append((dev.replace("/dev/", ""), mnt))
    return sorted(disks, key=lambda d: d[1])


def mount_points():
    """Every mount point (real disks, tmpfs, bind mounts...)."""
    return sorted({line.split()[1].replace("\\040", " ") for line in read("/proc/mounts").splitlines() if line.strip()})


def disk_io():
    io = {}
    for line in read("/proc/diskstats").splitlines():
        p = line.split()
        io[p[2]] = (int(p[5]) * 512, int(p[9]) * 512)
    return io


def net_dev():
    stats = {}
    for line in read("/proc/net/dev").splitlines()[2:]:
        name, data = line.split(":", 1)
        p = data.split()
        stats[name.strip()] = (int(p[0]), int(p[8]))
    return stats


def default_iface(stats):
    for name in sorted(stats):
        if name != "lo" and read(f"/sys/class/net/{name}/operstate").strip() == "up":
            return name
    return next((n for n in sorted(stats) if n != "lo"), "lo")


def pids():
    """Process ids now running."""
    try:
        return [int(n) for n in os.listdir("/proc") if n.isdigit()]
    except OSError:
        return []


def process(pid):
    """What /proc/<pid>/stat says: name, state, ppid, pgid, ticks (cpu time), threads, start, rss (bytes).
    None if the process is gone."""
    stat = read(f"/proc/{pid}/stat")
    try:
        end = stat.rindex(")")
        f = stat[end + 2 :].split()
        return {
            "name": stat[stat.index("(") + 1 : end],
            "state": f[0],
            "ppid": int(f[1]),
            "pgid": int(f[2]),
            "ticks": int(f[11]) + int(f[12]),
            "threads": int(f[17]),
            "start": f[19],
            "rss": int(f[21]) * PAGE,
        }
    except (ValueError, IndexError):
        return None


def alive(pid):
    info = process(pid)
    return info is not None and info["state"] != "Z"


def process_tree(root_pid):
    """The group of a process and everything descended from it."""
    children, members = {}, {root_pid}
    for pid in pids():
        info = process(pid)
        if info is None:
            continue
        children.setdefault(info["ppid"], []).append(pid)
        if info["pgid"] == root_pid:
            members.add(pid)
    seen, pending = set(), list(members)
    while pending:
        pid = pending.pop()
        if pid not in seen:
            seen.add(pid)
            pending.extend(children.get(pid, []))
    return seen


class Gpu:

    def __init__(self):
        self.data = None
        self.available = shutil.which("nvidia-smi") is not None
        if self.available:
            threading.Thread(target=self.poll, daemon=True).start()

    def poll(self):
        query = "name,utilization.gpu,temperature.gpu,memory.used,memory.total,power.draw"
        while True:
            out = module_cli.capture(["nvidia-smi", f"--query-gpu={query}", "--format=csv,noheader,nounits"], timeout=5)[1]
            try:
                p = [x.strip() for x in out.strip().splitlines()[0].split(",")]
                self.data = {
                    "name": p[0],
                    "util": float(p[1]),
                    "temp": float(p[2]),
                    "mem_used": float(p[3]) * 2**20,
                    "mem_total": float(p[4]) * 2**20,
                    "power": float(p[5]) if p[5].replace(".", "").isdigit() else None,
                }
            except (ValueError, IndexError):
                self.data = None
            time.sleep(2)
