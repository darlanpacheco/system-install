#!/usr/bin/env python3


import os
import pwd
import signal
import time

import module_cli
import module_modal
import module_system
import module_ui

INTERVAL = 1.0
HISTORY = 60


class Procs:
    def __init__(self):
        self.prev = {}
        self.cmd = {}
        self.users = {}
        self.prev_time = time.time()
        self.total_mem = module_system.meminfo().get("MemTotal", 1)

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
        for entry in map(str, module_system.pids()):
            pid = int(entry)
            info = module_system.process(pid)
            try:
                uid = os.stat(f"/proc/{pid}").st_uid
            except OSError:
                continue
            if info is None:
                continue
            name, ticks, threads, start, rss = info["name"], info["ticks"], info["threads"], info["start"], info["rss"]
            key = (pid, start)
            current[key] = ticks
            cpu = 0.0
            if key in self.prev:
                cpu = (ticks - self.prev[key]) / module_system.TICKS / dt * 100
            if key not in self.cmd:
                raw = module_system.read(f"/proc/{pid}/cmdline").replace("\0", " ").strip()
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


class Top:
    def __init__(self, c):
        self.c = c
        self.procs_src = Procs()
        self.gpu = module_system.Gpu()
        self.model = module_system.cpu_model()
        self.cpu_temp_path = module_system.find_hwmon("k10temp", "coretemp", "zenpower")
        self.nvme_temp_path = module_system.find_hwmon("nvme")
        self.disks = module_system.disk_list()
        self.last_cpu = module_system.cpu_times()
        self.cpu_pct = []
        self.freq = None
        self.cpu_temp = None
        self.mem = module_system.meminfo()
        self.last_io = module_system.disk_io()
        self.io_rate = {}
        self.disk_temp = None
        net = module_system.net_dev()
        self.iface = module_system.default_iface(net)
        self.last_net = net
        self.down = [0] * HISTORY
        self.up = [0] * HISTORY
        self.net_total = (0, 0)
        self.procs = []
        self.last_t = time.time()
        self.view = module_ui.ListView()
        self.vim = module_modal.Modal(insert_keys=("/",), allow=("up", "down"))  # insert mode = typing the filter
        self.selected = None
        self.sort = "cpu"
        self.filter = ""
        self.load = (0, 0, 0)
        self.uptime = 0

    def sample(self):
        now = time.time()
        dt = max(now - self.last_t, 0.001)
        self.last_t = now

        cur = module_system.cpu_times()
        self.cpu_pct = []
        for (_, t1, i1), (_, t0, i0) in zip(cur, self.last_cpu):
            self.cpu_pct.append(100 * (1 - (i1 - i0) / max(t1 - t0, 1)))
        self.last_cpu = cur
        self.freq = module_system.cpu_freq()
        self.cpu_temp = module_system.read_temp(self.cpu_temp_path)
        self.disk_temp = module_system.read_temp(self.nvme_temp_path)
        self.mem = module_system.meminfo()
        self.load = tuple(float(x) for x in module_system.read("/proc/loadavg").split()[:3])
        self.uptime = float(module_system.read("/proc/uptime").split()[0])

        io = module_system.disk_io()
        self.disks = module_system.disk_list()
        for dev, _ in self.disks:
            if dev in io and dev in self.last_io:
                r = (io[dev][0] - self.last_io[dev][0]) / dt
                w = (io[dev][1] - self.last_io[dev][1]) / dt
                self.io_rate[dev] = (r, w)
        self.last_io = io

        net = module_system.net_dev()
        if self.iface in net and self.iface in self.last_net:
            d = (net[self.iface][0] - self.last_net[self.iface][0]) / dt
            u = (net[self.iface][1] - self.last_net[self.iface][1]) / dt
            self.down = (self.down + [max(d, 0)])[-HISTORY:]
            self.up = (self.up + [max(u, 0)])[-HISTORY:]
        self.net_total = net.get(self.iface, (0, 0))
        self.last_net = net

        self.procs = self.procs_src.sample()

    def visible(self):
        procs = self.procs
        if self.filter:
            q = self.filter.lower()
            procs = [p for p in procs if q in p["name"].lower() or q in p["cmd"].lower() or q == str(p["pid"])]
        return sorted(procs, key=lambda p: p[self.sort], reverse=True)

    @property
    def filtering(self):
        return self.vim.mode == module_modal.INSERT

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
        if not module_ui.confirm(self.c, f"{label} {p['name']} ({p['pid']})?"):
            self.c.toast("Cancelled")
            return
        try:
            os.kill(p["pid"], sig)
            self.c.toast(f"Sent {signal.Signals(sig).name} to {p['name']} ({p['pid']})")
        except ProcessLookupError:
            self.c.toast("Process already gone")
        except PermissionError:
            self.c.toast("Permission denied")

    def panel_cpu(self, y, x, h, w):
        c = self.c
        n = len(self.cpu_pct) - 1
        c.box(y, x, h, w, "cpu", f"{self.freq:.1f} GHz" if self.freq else "")
        total = self.cpu_pct[0] if self.cpu_pct else 0
        c.put(y + 1, x + 2, self.model[: w - 6], module_ui.style("bold"))
        temp = f"{self.cpu_temp:.0f}°C" if self.cpu_temp is not None else ""
        c.gauge(y + 2, x + 2, w - 4, "CPU", total, temp, label_w=4)
        if temp:
            c.put(y + 2, x + w - 2 - len(temp), temp, module_ui.style(module_ui.temp_color(self.cpu_temp)))
        col_w = (w - 4) // 2
        rows = (n + 1) // 2
        for i in range(n):
            cy = y + 3 + i % rows
            if cy >= y + h - 2:
                continue
            c.gauge(cy, x + 2 + (i // rows) * col_w, col_w - 1, f"C{i}", self.cpu_pct[i + 1], label_w=4)
        up = int(self.uptime)
        text = f"Load avg: {self.load[0]:.2f} {self.load[1]:.2f} {self.load[2]:.2f}   up {up // 3600:02d}:{up // 60 % 60:02d}:{up % 60:02d}"
        c.put(y + h - 2, x + 2, text, module_ui.style("caption"))

    def panel_gpu(self, y, x, h, w):
        c, g = self.c, self.gpu.data
        name = g["name"].replace("NVIDIA GeForce ", "")[: w - 12] if g else ""
        c.box(y, x, h, w, "gpu", name)
        if not g:
            c.put(y + 1, x + 2, "nvidia-smi not responding", module_ui.style("muted"))
            return
        temp = f"{g['temp']:.0f}°C"
        c.gauge(y + 1, x + 2, w - 4, "GPU", g["util"], temp)
        c.put(y + 1, x + w - 2 - len(temp), temp, module_ui.style(module_ui.temp_color(g["temp"])))
        mp = g["mem_used"] / g["mem_total"] * 100
        c.gauge(y + 2, x + 2, w - 4, "VRM", mp, f"{module_ui.human(g['mem_used'])}/{module_ui.human(g['mem_total'])}")
        if g["power"] is not None and h > 4:
            c.put(y + 3, x + 2, f"Power: {g['power']:.0f} W", module_ui.style("caption"))

    def panel_mem(self, y, x, h, w):
        c, m = self.c, self.mem
        c.box(y, x, h, w, "memory", module_ui.human(m["MemTotal"]))
        used = m["MemTotal"] - m["MemAvailable"]
        c.gauge(y + 1, x + 2, w - 4, "RAM", used / m["MemTotal"] * 100, module_ui.human(used))
        if h > 4:
            text = f"Avail {module_ui.human(m['MemAvailable'])}  Cached {module_ui.human(m['Cached'])}  Free {module_ui.human(m['MemFree'])}"
            c.put(y + 2, x + 2, text, module_ui.style("caption"))
        st, sf = m.get("SwapTotal", 0), m.get("SwapFree", 0)
        if st:
            c.gauge(y + h - 2, x + 2, w - 4, "SWP", (st - sf) / st * 100, module_ui.human(st - sf))

    def panel_disks(self, y, x, h, w):
        c = self.c
        right = f"nvme {self.disk_temp:.0f}°C" if self.disk_temp is not None else ""
        c.box(y, x, h, w, "disks", right)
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
            c.gauge(row, x + 2, w - 4, module_ui.clip(mnt, 12), used / total * 100 if total else 0, f"{module_ui.human(used)}/{module_ui.human(total)}", label_w=14)
            row += 1
        r = sum(v[0] for v in self.io_rate.values())
        wr = sum(v[1] for v in self.io_rate.values())
        c.put(y + h - 2, x + 2, f"I/O  ▼ {module_ui.human(r, True):<11} ▲ {module_ui.human(wr, True)}", module_ui.style("caption"))

    def panel_net(self, y, x, h, w):
        c = self.c
        c.box(y, x, h, w, "net", self.iface)
        width = w - 4 - 12
        top = max(max(self.down), max(self.up), 10 * 1024)
        for i, (arrow, data, pair) in enumerate((("▼", self.down, "down"), ("▲", self.up, "up"))):
            if i + 1 >= h - 1:
                break
            c.put(y + 1 + i, x + 2, arrow, module_ui.style(pair, bold=True))
            c.put(y + 1 + i, x + 4, f"{module_ui.human(data[-1], True):>10}", module_ui.style("bold"))
            c.put(y + 1 + i, x + 15, module_ui.spark(data, width, top), module_ui.style(pair))
        if h > 4:
            rx, tx = self.net_total
            c.put(y + 3, x + 2, f"Total ▼ {module_ui.human(rx)}  ▲ {module_ui.human(tx)}", module_ui.style("caption"))

    def panel_procs(self, y, x, h, w):
        c = self.c
        procs = self.visible()
        toast = c.toast_active()
        hint = "t terminate  x kill  / filter  c/m sort  :q quit"
        start = c.box(y, x, h, w, "processes", f"{self.sort} {len(procs)}/{len(self.procs)}",
              footer=toast or hint, footer_role="alert" if toast else None,
              reserve=self.vim.width)
        self.vim.draw(c, y + h - 1, start)
        if self.filter or self.filtering:
            label = f"filter: {self.filter}" + ("_" if self.filtering else "")
            c.put(y, x + 10, label, module_ui.style("alert"))

        fixed = 7 + 1 + 16 + 1 + 4 + 1 + 8 + 1 + 7 + 1 + 6
        cmd_w = max(w - 4 - fixed - 1, 0)
        head = f"{'Pid':>7} {'Program':<16} {'Command':<{cmd_w}} {'Thr':>4} {'User':<8} {'Mem':>7} {'Cpu%':>6}"
        c.put(y + 1, x + 2, head[: w - 4], module_ui.style("bold"))

        if self.selected is not None and any(p["pid"] == self.selected for p in procs):
            self.view.cursor = next(i for i, p in enumerate(procs) if p["pid"] == self.selected)
        elif procs:
            self.view.cursor = min(self.view.cursor, len(procs) - 1)
            self.selected = procs[self.view.cursor]["pid"]

        def paint(c, yy, xx, ww, p, selected):
            line = (
                f"{p['pid']:>7} {p['name'][:16]:<16} {p['cmd'][:cmd_w]:<{cmd_w}} "
                f"{p['threads']:>4} {p['user'][:8]:<8} {module_ui.human(p['mem']):>7} {p['cpu']:>6.1f}"
            )
            if selected:
                c.put(yy, xx, line[:ww].ljust(ww), module_ui.highlight())
            else:
                c.put(yy, xx, line[:ww])
                c.put(yy, xx + ww - 6, f"{p['cpu']:>6.1f}", module_ui.style(module_ui.usage_color(min(p["cpu"], 100))))

        self.view.draw(c, y + 2, x + 2, h - 3, w - 4, procs, paint)

    def columns(self, w):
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

        top = 0
        limit = h - top - 10
        cols = self.columns(w)
        for _, panels in cols:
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
                    ph = top + zone - y
                fn(y, x, ph, cw)
                y += ph
            x += cw
        self.panel_procs(top + zone, 0, h - top - zone, w)
        c.refresh()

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
            event = self.vim.feed(k)
            if event is None:
                continue
            procs = self.visible()
            if event.kind == "mode":
                if event.value == module_modal.NORMAL:
                    self.filter = ""  # Esc cancels the filter
                continue
            if event.kind == "command":
                if event.value in module_modal.QUIT:
                    return
                continue
            if event.kind == "move":
                self.move(module_ui.Navigator.step(event.value) * event.count, procs)
                continue
            if self.filtering:
                if event.value == "enter":
                    self.vim.set_mode(module_modal.NORMAL)
                else:
                    field = module_ui.Input(self.filter)
                    field.handle(event.value)
                    self.filter = field.text
                continue
            k = event.value
            if k == "ctrl-c":
                return
            elif k == "t":
                self.send(signal.SIGTERM, procs)
            elif k in ("x", "delete"):
                self.send(signal.SIGKILL, procs)
            elif k == "esc":
                self.filter = ""
            elif k in ("c", "m"):
                self.sort = {"c": "cpu", "m": "mem"}[k]


if __name__ == "__main__":
    module_cli.parse("System monitor: cpu, gpu, memory, disks, network and processes.")
    module_ui.run(lambda c: Top(c).run())
