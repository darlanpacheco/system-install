#!/usr/bin/env python3

# btop-like system monitor. Standard library only: reads /proc, /sys and nvidia-smi.

import glob
import os
import pwd
import signal
import subprocess
import threading
import time

import ui

INTERVAL = 1.0
HISTORY = 60
TICKS = os.sysconf("SC_CLK_TCK")
PAGE = os.sysconf("SC_PAGE_SIZE")
REAL_FS = {"btrfs", "ext4", "ext3", "xfs", "vfat", "f2fs", "ntfs", "ntfs3", "exfat"}


# ---------- data collection ----------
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


def read_volume():
    try:
        out = subprocess.run(
            ["wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@"], capture_output=True, text=True, timeout=1
        ).stdout.split()
        return int(float(out[1]) * 100)
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        return None


class Gpu:
    """nvidia-smi runs in a background thread so it never stalls the screen."""

    def __init__(self):
        self.data = None
        self.available = bool(subprocess.getoutput("command -v nvidia-smi"))
        if self.available:
            threading.Thread(target=self.poll, daemon=True).start()

    def poll(self):
        query = "name,utilization.gpu,temperature.gpu,memory.used,memory.total,power.draw"
        while True:
            try:
                out = subprocess.run(
                    ["nvidia-smi", f"--query-gpu={query}", "--format=csv,noheader,nounits"],
                    capture_output=True,
                    text=True,
                    timeout=5,
                ).stdout.strip()
                p = [x.strip() for x in out.splitlines()[0].split(",")]
                self.data = {
                    "name": p[0],
                    "util": float(p[1]),
                    "temp": float(p[2]),
                    "mem_used": float(p[3]) * 2**20,
                    "mem_total": float(p[4]) * 2**20,
                    "power": float(p[5]) if p[5].replace(".", "").isdigit() else None,
                }
            except (OSError, ValueError, IndexError, subprocess.SubprocessError):
                self.data = None
            time.sleep(2)


class Procs:
    def __init__(self):
        self.prev = {}
        self.cmd = {}
        self.users = {}
        self.prev_time = time.time()
        self.total_mem = meminfo().get("MemTotal", 1)

    def user(self, uid):
        if uid not in self.users:
            try:
                self.users[uid] = pwd.getpwuid(uid).pw_name
            except KeyError:
                self.users[uid] = str(uid)
        return self.users[uid]

    def sample(self):
        now = time.time()
        dt = max(now - self.prev_time, 0.001)
        self.prev_time = now
        procs, current = [], {}
        for entry in os.listdir("/proc"):
            if not entry.isdigit():
                continue
            pid = int(entry)
            try:
                stat = read(f"/proc/{pid}/stat")
                end = stat.rindex(")")
                name = stat[stat.index("(") + 1 : end]
                f = stat[end + 2 :].split()
                ticks = int(f[11]) + int(f[12])
                threads, start, rss = int(f[17]), f[19], int(f[21]) * PAGE
                uid = os.stat(f"/proc/{pid}").st_uid
            except (OSError, ValueError, IndexError):
                continue
            key = (pid, start)
            current[key] = ticks
            cpu = 0.0
            if key in self.prev:
                cpu = (ticks - self.prev[key]) / TICKS / dt * 100
            if key not in self.cmd:
                raw = read(f"/proc/{pid}/cmdline").replace("\0", " ").strip()
                self.cmd[key] = raw or f"[{name}]"
            procs.append(
                {
                    "pid": pid,
                    "name": name,
                    "cmd": self.cmd[key],
                    "threads": threads,
                    "user": self.user(uid),
                    "mem": rss,
                    "cpu": max(cpu, 0.0),
                }
            )
        self.prev = current
        self.cmd = {k: v for k, v in self.cmd.items() if k in current}
        return procs



# ---------- application ----------
class Top:
    filtering = False

    def __init__(self, c):
        self.c = c
        self.procs_src = Procs()
        self.gpu = Gpu()
        self.model = cpu_model()
        self.cpu_temp_path = find_hwmon("k10temp", "coretemp", "zenpower")
        self.nvme_temp_path = find_hwmon("nvme")
        self.disks = disk_list()
        self.last_cpu = cpu_times()
        self.cpu_pct = []
        self.freq = None
        self.cpu_temp = None
        self.mem = meminfo()
        self.last_io = disk_io()
        self.io_rate = {}
        self.disk_temp = None
        net = net_dev()
        self.iface = default_iface(net)
        self.last_net = net
        self.down = [0] * HISTORY
        self.up = [0] * HISTORY
        self.net_total = (0, 0)
        self.procs = []
        self.last_t = time.time()
        # processos
        self.view = ui.ListView()
        self.nav = ui.Navigator()
        self.selected = None
        self.sort = "cpu"
        self.reverse = False
        self.filter = ""
        self.load = (0, 0, 0)
        self.uptime = 0
        self.volume = None

    # --- sampling ---
    def sample(self):
        now = time.time()
        dt = max(now - self.last_t, 0.001)
        self.last_t = now

        cur = cpu_times()
        self.cpu_pct = []
        for (_, t1, i1), (_, t0, i0) in zip(cur, self.last_cpu):
            self.cpu_pct.append(100 * (1 - (i1 - i0) / max(t1 - t0, 1)))
        self.last_cpu = cur
        self.freq = cpu_freq()
        self.cpu_temp = read_temp(self.cpu_temp_path)
        self.disk_temp = read_temp(self.nvme_temp_path)
        self.mem = meminfo()
        self.load = tuple(float(x) for x in read("/proc/loadavg").split()[:3])
        self.uptime = float(read("/proc/uptime").split()[0])

        io = disk_io()
        self.disks = disk_list()
        for dev, _ in self.disks:
            if dev in io and dev in self.last_io:
                r = (io[dev][0] - self.last_io[dev][0]) / dt
                w = (io[dev][1] - self.last_io[dev][1]) / dt
                self.io_rate[dev] = (r, w)
        self.last_io = io

        net = net_dev()
        if self.iface in net and self.iface in self.last_net:
            d = (net[self.iface][0] - self.last_net[self.iface][0]) / dt
            u = (net[self.iface][1] - self.last_net[self.iface][1]) / dt
            self.down = (self.down + [max(d, 0)])[-HISTORY:]
            self.up = (self.up + [max(u, 0)])[-HISTORY:]
        self.net_total = net.get(self.iface, (0, 0))
        self.last_net = net

        self.procs = self.procs_src.sample()
        self.volume = read_volume()

    def cycle_iface(self):
        names = sorted(n for n in self.last_net if n != "lo") or ["lo"]
        self.iface = names[(names.index(self.iface) + 1) % len(names)] if self.iface in names else names[0]
        self.down, self.up = [0] * HISTORY, [0] * HISTORY

    # --- process list ---
    def visible(self):
        procs = self.procs
        if self.filter:
            q = self.filter.lower()
            procs = [p for p in procs if q in p["name"].lower() or q in p["cmd"].lower() or q == str(p["pid"])]
        asc = self.sort in ("pid", "name")
        return sorted(procs, key=lambda p: p[self.sort], reverse=(not asc) != self.reverse)

    def move(self, delta, procs):
        if not procs:
            return
        idx = next((i for i, p in enumerate(procs) if p["pid"] == self.selected), self.view.cursor)
        idx = max(0, min(len(procs) - 1, idx + delta))
        self.view.cursor, self.selected = idx, procs[idx]["pid"]

    def send(self, sig, procs):
        p = next((p for p in procs if p["pid"] == self.selected), None)
        if not p:
            return
        label = "Terminate" if sig == signal.SIGTERM else "Kill"
        self.draw()
        if not ui.confirm(self.c, f"{label} {p['name']} ({p['pid']})?"):
            self.c.toast("Cancelled")
            return
        try:
            os.kill(p["pid"], sig)
            self.c.toast(f"Sent {signal.Signals(sig).name} to {p['name']} ({p['pid']})")
        except ProcessLookupError:
            self.c.toast("Process already gone")
        except PermissionError:
            self.c.toast("Permission denied")

    # --- panels ---
    def panel_cpu(self, y, x, h, w):
        c = self.c
        n = len(self.cpu_pct) - 1
        c.box(y, x, h, w, "cpu", ui.GREEN, f"{self.freq:.1f} GHz" if self.freq else "")
        total = self.cpu_pct[0] if self.cpu_pct else 0
        c.put(y + 1, x + 2, self.model[: w - 6], ui.BOLD)
        temp = f"{self.cpu_temp:.0f}°C" if self.cpu_temp is not None else ""
        c.gauge(y + 2, x + 2, w - 4, "CPU", total, temp, label_w=4)
        if temp:
            c.put(y + 2, x + w - 2 - len(temp), temp, ui.style(ui.temp_color(self.cpu_temp)))
        col_w = (w - 4) // 2
        rows = (n + 1) // 2
        for i in range(n):
            cy = y + 3 + i % rows
            if cy >= y + h - 2:
                continue
            c.gauge(cy, x + 2 + (i // rows) * col_w, col_w - 1, f"C{i}", self.cpu_pct[i + 1], label_w=4)
        up = int(self.uptime)
        text = f"Load avg: {self.load[0]:.2f} {self.load[1]:.2f} {self.load[2]:.2f}   up {up // 3600:02d}:{up // 60 % 60:02d}:{up % 60:02d}"
        c.put(y + h - 2, x + 2, text, ui.style(ui.GRAY, ui.BOLD))

    def panel_gpu(self, y, x, h, w):
        c, g = self.c, self.gpu.data
        name = g["name"].replace("NVIDIA GeForce ", "")[: w - 12] if g else ""
        c.box(y, x, h, w, "gpu", ui.CYAN, name)
        if not g:
            c.put(y + 1, x + 2, "nvidia-smi not responding", ui.style(ui.GRAY))
            return
        temp = f"{g['temp']:.0f}°C"
        c.gauge(y + 1, x + 2, w - 4, "GPU", g["util"], temp)
        c.put(y + 1, x + w - 2 - len(temp), temp, ui.style(ui.temp_color(g["temp"])))
        mp = g["mem_used"] / g["mem_total"] * 100
        c.gauge(y + 2, x + 2, w - 4, "VRM", mp, f"{ui.human(g['mem_used'])}/{ui.human(g['mem_total'])}")
        if g["power"] is not None and h > 4:
            c.put(y + 3, x + 2, f"Power: {g['power']:.0f} W", ui.style(ui.GRAY, ui.BOLD))

    def panel_mem(self, y, x, h, w):
        c, m = self.c, self.mem
        c.box(y, x, h, w, "mem", ui.YELLOW, ui.human(m["MemTotal"]))
        used = m["MemTotal"] - m["MemAvailable"]
        c.gauge(y + 1, x + 2, w - 4, "RAM", used / m["MemTotal"] * 100, ui.human(used))
        if h > 4:
            text = f"Avail {ui.human(m['MemAvailable'])}  Cached {ui.human(m['Cached'])}  Free {ui.human(m['MemFree'])}"
            c.put(y + 2, x + 2, text, ui.style(ui.GRAY, ui.BOLD))
        st, sf = m.get("SwapTotal", 0), m.get("SwapFree", 0)
        if st:
            c.gauge(y + h - 2, x + 2, w - 4, "SWP", (st - sf) / st * 100, ui.human(st - sf))

    def panel_disks(self, y, x, h, w):
        c = self.c
        right = f"nvme {self.disk_temp:.0f}°C" if self.disk_temp is not None else ""
        c.box(y, x, h, w, "disks", ui.BLUE, right)
        row = y + 1
        for dev, mnt in self.disks:
            if row >= y + h - 2:
                break
            try:
                st = os.statvfs(mnt)
            except OSError:
                continue
            total = st.f_blocks * st.f_frsize
            used = total - st.f_bfree * st.f_frsize
            c.gauge(row, x + 2, w - 4, ui.clip(mnt, 12), used / total * 100 if total else 0, f"{ui.human(used)}/{ui.human(total)}", label_w=14)
            row += 1
        r = sum(v[0] for v in self.io_rate.values())
        wr = sum(v[1] for v in self.io_rate.values())
        c.put(y + h - 2, x + 2, f"I/O  ▼ {ui.human(r, True):<11} ▲ {ui.human(wr, True)}", ui.style(ui.GRAY, ui.BOLD))

    def panel_net(self, y, x, h, w):
        c = self.c
        c.box(y, x, h, w, "net", ui.MAGENTA, self.iface)
        width = w - 4 - 12
        top = max(max(self.down), max(self.up), 10 * 1024)
        for i, (arrow, data, pair) in enumerate((("▼", self.down, ui.GREEN), ("▲", self.up, ui.RED))):
            if i + 1 >= h - 1:
                break
            c.put(y + 1 + i, x + 2, arrow, ui.style(pair, ui.BOLD))
            c.put(y + 1 + i, x + 4, f"{ui.human(data[-1], True):>10}", ui.BOLD)
            c.put(y + 1 + i, x + 15, ui.spark(data, width, top), ui.style(pair))
        if h > 4:
            rx, tx = self.net_total
            c.put(y + 3, x + 2, f"Total ▼ {ui.human(rx)}  ▲ {ui.human(tx)}", ui.style(ui.GRAY, ui.BOLD))

    def panel_procs(self, y, x, h, w):
        c = self.c
        procs = self.visible()
        arrow = "↑" if (self.sort in ("pid", "name")) != self.reverse else "↓"
        c.box(y, x, h, w, "proc", ui.RED, f"{self.sort}{arrow} {len(procs)}/{len(self.procs)}")
        if self.filter or self.filtering:
            label = f"filter: {self.filter}" + ("_" if self.filtering else "")
            c.put(y, x + 10, label, ui.style(ui.YELLOW, ui.BOLD))

        fixed = 7 + 1 + 16 + 1 + 4 + 1 + 8 + 1 + 7 + 1 + 6
        cmd_w = max(w - 4 - fixed - 1, 0)
        head = f"{'Pid':>7} {'Program':<16} {'Command':<{cmd_w}} {'Thr':>4} {'User':<8} {'Mem':>7} {'Cpu%':>6}"
        c.put(y + 1, x + 2, head[: w - 4], ui.BOLD)

        # the selection follows the PID even when the list reorders
        if self.selected is not None and any(p["pid"] == self.selected for p in procs):
            self.view.cursor = next(i for i, p in enumerate(procs) if p["pid"] == self.selected)
        elif procs:
            self.view.cursor = min(self.view.cursor, len(procs) - 1)
            self.selected = procs[self.view.cursor]["pid"]

        def paint(c, yy, xx, ww, p, selected):
            line = (
                f"{p['pid']:>7} {p['name'][:16]:<16} {p['cmd'][:cmd_w]:<{cmd_w}} "
                f"{p['threads']:>4} {p['user'][:8]:<8} {ui.human(p['mem']):>7} {p['cpu']:>6.1f}"
            )
            if selected:
                c.put(yy, xx, line[:ww].ljust(ww), ui.style(ui.SELECTED))
            else:
                c.put(yy, xx, line[:ww])
                c.put(yy, xx + ww - 6, f"{p['cpu']:>6.1f}", ui.style(ui.usage_color(min(p["cpu"], 100))))

        self.view.draw(c, y + 2, x + 2, h - 3, w - 4, procs, paint)

        msg = c.toast_active()
        if msg:
            c.put(y + h - 1, x + 2, f" {msg} "[: w - 4], ui.style(ui.YELLOW, ui.BOLD))
        else:
            hint = " ik select  t terminate  x kill  / filter  c/m/p/n sort  r reverse  tab iface  q quit "
            c.put(y + h - 1, x + 2, hint[: w - 4], ui.style(ui.GRAY, ui.BOLD))

    def draw_header(self, c):
        g = self.gpu.data
        m = self.mem
        root = os.statvfs("/")
        parts = [
            f"VOLUME {self.volume if self.volume is not None else '-'}",
            f"CPU {self.cpu_temp:.0f}" if self.cpu_temp is not None else "CPU -",
            f"GPU {g['temp']:.0f}" if g else "GPU -",
            f"MEMV {(m['MemTotal'] - m['MemAvailable']) / 2**30:.1f}",
            f"MEMNV {(root.f_blocks - root.f_bfree) * root.f_frsize / 2**30:.1f}",
        ]
        w = c.size()[1]
        c.box(0, 0, 3, w, "stats", ui.GRAY)
        c.header(1, "", time.strftime("%H:%M %a %m-%d"), " ".join(parts), ui.style(ui.GRAY, ui.BOLD), x=2, w=w - 4)

    # --- layout ---
    def columns(self, w):
        """Top panels grouped into columns: [(width%, [(min height, panel)])]."""
        ncores = max(len(self.cpu_pct) - 1, 1)
        cpu = (4 + (ncores + 1) // 2 + 1, self.panel_cpu)
        gpu = (5, self.panel_gpu) if self.gpu.available else None
        mem = (5, self.panel_mem)
        disks = (3 + max(len(self.disks), 1), self.panel_disks)
        net = (5, self.panel_net)
        if w >= 130:
            cols = [(40, [cpu]), (30, [gpu, mem]), (30, [disks, net])]
        else:
            cols = [(45, [cpu]), (55, [gpu, mem, disks, net])]
        return [(pct, [p for p in panels if p]) for pct, panels in cols]

    def draw(self):
        c = self.c
        c.clear()
        h, w = c.size()
        if h < 14 or w < 60:
            c.put(0, 0, "terminal too small")
            c.refresh()
            return
        self.draw_header(c)

        top = 3  # the stats window takes the first 3 rows
        limit = h - top - 10  # leave at least 10 rows for the processes
        cols = self.columns(w)
        for _, panels in cols:  # drop panels that do not fit
            while panels and sum(p[0] for p in panels) > limit:
                panels.pop()
        cols = [col for col in cols if col[1]]
        zone = max(sum(p[0] for p in panels) for _, panels in cols)

        x = 0
        for n, (pct, panels) in enumerate(cols):
            cw = w - x if n == len(cols) - 1 else w * pct // 100
            y = top
            for k, (ph, fn) in enumerate(panels):
                if k == len(panels) - 1:
                    ph = top + zone - y  # the last panel fills the column
                fn(y, x, ph, cw)
                y += ph
            x += cw
        self.panel_procs(top + zone, 0, h - top - zone, w)
        c.refresh()

    # --- loop ---
    def run(self):
        self.sample()
        due = time.time() + INTERVAL
        while True:
            if time.time() >= due:
                self.sample()
                due = time.time() + INTERVAL
            self.draw()
            k = self.c.key(100)
            if k is None or k == "resize":
                continue
            procs = self.visible()
            if self.filtering:
                if k == "enter":
                    self.filtering = False
                elif k == "esc":
                    self.filtering, self.filter = False, ""
                elif k == "backspace":
                    self.filter = self.filter[:-1]
                elif len(k) == 1 and k.isprintable():
                    self.filter += k
                continue
            delta = ui.Navigator.step(self.nav.action(k))
            if delta is not None:
                self.move(delta, procs)
                continue
            if k in ("q", "ctrl-c"):
                return
            elif k == "t":
                self.send(signal.SIGTERM, procs)
            elif k in ("x", "delete"):
                self.send(signal.SIGKILL, procs)
            elif k == "/":
                self.filtering = True
            elif k == "esc":
                self.filter = ""
            elif k in ("c", "m", "p", "n"):
                self.sort = {"c": "cpu", "m": "mem", "p": "pid", "n": "name"}[k]
            elif k == "r":
                self.reverse = not self.reverse
            elif k == "tab":
                self.cycle_iface()


if __name__ == "__main__":
    ui.run(lambda c: Top(c).run())
